"""
受控的 HTTP 传输层（讲解版）

这个文件只做一件事：把一次模型请求安全地发出去，并把响应读回来。
它不解析业务 JSON，只负责“连接、发送、限时、收字节”。

与 code/chapter06/shared/transport.py 的逻辑一致，只增加了中文注释。
"""

import http.client
import json
import math
import os
from pathlib import Path
import socket
import sys
import threading
import time
from urllib.parse import urlsplit

# 当前文件在 a_learner/chapter06/shared/ 下，
# parents[2] 就是 a_learner/，chat_response.py 放在那里。
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from chat_response import ResponseError, TextResponse  # noqa: E402


def settings():
    """读取并校验超时、流式开关等传输配置。

    三个超时的区别：
        connect：建立 TCP 连接最多等多久
        read   ：两次读取之间最多等多久
        total  ：整个请求从开始到结束最多等多久（最硬的上限）
    """
    result = {}

    for name, default in [('connect', 15), ('read', 120), ('total', 300)]:
        value = float(os.getenv('LLM_' + name.upper() + '_TIMEOUT', default))
        # 必须是有限正数，且不超过 1800 秒，避免误填成 0 或无穷大。
        if not math.isfinite(value) or not 0 < value <= 1800:
            raise ValueError('请求超时必须是 0 到 1800 秒之间的有限正数。')
        result[name] = value

    # 默认开启流式；LLM_STREAM=0 可以关掉。
    stream = os.getenv('LLM_STREAM', '1')
    if stream not in ('0', '1'):
        raise ValueError('LLM_STREAM 只能为 0 或 1。')
    result['stream'] = stream == '1'
    return result


def complete(endpoint, key, payload, options, record):
    """发送一次 POST 请求，读完整响应并返回解析后的结果。

    endpoint：完整地址，例如 https://api.deepseek.com/chat/completions
    key     ：API 密钥，会放进 Authorization 头
    payload ：请求体（Python 对象）
    options ：settings() 返回的超时与流式配置
    record  ：审计记录，函数会把当前阶段、状态码、耗时写进去
    """
    url = urlsplit(endpoint)

    # 根据协议选择 HTTPS 或 HTTP 连接。
    connection_type = http.client.HTTPSConnection if url.scheme == 'https' else http.client.HTTPConnection
    connection = connection_type(url.hostname, url.port, timeout=min(options['connect'], options['total']))

    expired = threading.Event()   # 总超时是否已经触发
    sockets = []                  # 已经建立的 socket，超时时要主动关掉
    decoder = None                # 响应解码器，稍后创建
    start = time.monotonic()

    def expire():
        """总超时的处理：标记过期，并强制关闭 socket。

        只靠 socket 的读超时不够：服务可能一点点地发数据，
        每次都没超过 read 超时，但整体已经拖了很久。
        所以额外用一个定时器守住 total 这条线。
        """
        expired.set()
        for active_socket in sockets:
            try:
                active_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # 守护线程定时器：到点就执行 expire。daemon=True 表示它不会阻止进程退出。
    timer = threading.Timer(options['total'], expire)
    timer.daemon = True
    timer.start()

    try:
        record['phase'] = 'connecting'
        connection.connect()
        active_socket = connection.sock
        sockets.append(active_socket)

        if expired.is_set():
            raise ResponseError('total_timeout', '请求超过总时限。')

        # 读取超时不能超过“总剩余时间”，否则可能突破总时限。
        active_socket.settimeout(min(options['read'], options['total'] - (time.monotonic() - start)))

        record['phase'] = 'sending_request'
        connection.request(
            'POST',
            url.path or '/',
            body=json.dumps(payload).encode('utf8'),
            headers={
                'Content-Type': 'application/json',
                'Authorization': 'Bearer ' + key,
            },
        )

        record['phase'] = 'waiting_headers'
        response = connection.getresponse()
        # 记录状态码和响应类型（JSON 还是 SSE），方便排查。
        record.update(
            http_status=response.status,
            content_type=response.getheader('Content-Type', ''),
            headers_seconds=round(time.monotonic() - start, 3),
        )

        if response.status != 200:
            raise ResponseError('http_error', '服务返回 HTTP ' + str(response.status) + '。')

        record['phase'] = 'reading_body'

        # TextResponse 同时支持普通 JSON 和 SSE 流式响应。
        decoder = TextResponse(record['content_type'])
        record['protocol'] = decoder.protocol

        # 每次读一小块（8192 字节），喂给解码器，直到它认为响应结束。
        while not decoder.done:
            if expired.is_set():
                raise ResponseError('total_timeout', '请求超过总时限。')
            chunk = response.read1(8192)
            if not chunk:
                break
            # 只记录“第一次收到正文”的时间，用于观察首包延迟。
            if 'first_body_seconds' not in record:
                record['first_body_seconds'] = round(time.monotonic() - start, 3)
            decoder.feed(chunk)

        if expired.is_set():
            raise ResponseError('total_timeout', '请求超过总时限。')

        record['phase'] = 'validating_response'
        return decoder.finish()

    except Exception as error:
        # 把底层异常翻译成带错误码的 ResponseError，
        # 上层只关心错误码，不需要了解 socket 细节。
        if expired.is_set():
            raise ResponseError('total_timeout', '请求超过总时限。') from None
        if isinstance(error, http.client.IncompleteRead):
            raise ResponseError('incomplete_response', '响应连接在正文接收完成前中断。') from None
        if isinstance(error, (TimeoutError, socket.timeout)):
            code = 'connect_timeout' if record['phase'] == 'connecting' else 'read_timeout'
            raise ResponseError(code, '连接或读取等待超过配置时限。') from None
        raise
    finally:
        # 无论成功失败都要收尾：停掉定时器、关闭连接、
        # 把响应摘要、用量、字节数、事件数写回审计记录。
        timer.cancel()
        connection.close()
        if decoder is not None:
            record.update(
                response=decoder.public(),
                usage=decoder.usage or None,
                response_bytes=decoder.bytes,
                stream_events=decoder.events,
                stream_done=decoder.done,
            )
