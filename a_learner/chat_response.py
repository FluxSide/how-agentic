"""
响应解码器（讲解版）

这个文件负责把服务返回的内容变成“可以信任的回答”：
    - 支持普通 JSON 响应和 SSE 流式响应；
    - 只保留公开字段，不保留私有推理或错误正文；
    - 空回答、没收到结束标记、超过大小上限，都会被判为失败。

与 code/chat_response.py 的逻辑一致，只增加了中文注释。
"""

import json


class ResponseError(ValueError):
    """带错误码的响应异常。

    code 让上层可以区分超时、HTTP 错误、内容不完整等情况，
    而不需要解析错误消息文本。
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def numeric_usage(value):
    """只保留数值型的用量字段，去掉其它无关内容。

    服务的 usage 里可能混有嵌套对象或非数字字段，
    这里递归过滤，只留下 int/float，避免把奇怪的结构写进审计记录。
    """
    if not isinstance(value, dict):
        return {}
    return {
        k: numeric_usage(v) if isinstance(v, dict) else v
        for k, v in value.items()
        if isinstance(k, str) and (isinstance(v, dict) or type(v) in (int, float))
    }


class TextResponse:
    """消费 JSON 或 SSE 响应，并检查它是否是一个完整回答。"""

    def __init__(self, content_type):
        # 根据 Content-Type 判断响应类型：SSE 还是普通 JSON。
        self.protocol = 'sse' if 'text/event-stream' in content_type.lower() else 'json'
        self.buffer = b''        # 还没处理完的原始字节
        self.event = []          # 当前 SSE 事件累积的 data 行
        self.content = []        # 拼起来的回答文本
        self.tools = []          # 工具调用（本实验不使用）
        self.usage = {}          # 用量信息
        self.finish_reason = None
        self.done = False        # 是否收到 SSE 的 [DONE]
        self.events = 0          # 收到多少个 SSE 事件
        self.bytes = 0           # 一共读了多少字节

    def public(self):
        """返回可以写进审计记录的公开结果。

        只保留 usage 和 choices，不保留原始响应里可能存在的
        私有字段（例如推理过程、错误详情）。
        """
        return {
            'usage': self.usage or None,
            'choices': [{
                'finish_reason': self.finish_reason,
                'message': {
                    'content': ''.join(self.content),
                    'tool_calls': self.tools,
                },
            }],
        }

    def consume(self, value, streaming):
        """消费一个完整的响应对象（普通 JSON 一整个，SSE 一个事件）。"""
        if not isinstance(value, dict):
            raise ResponseError('invalid_response', '响应应为 JSON 对象。')

        # 有些服务会用 HTTP 200 + 正文里的 error 字段表示失败。
        if value.get('error') is not None:
            raise ResponseError('upstream_error', '服务在响应正文中报告了错误。')

        if isinstance(value.get('usage'), dict):
            self.usage = numeric_usage(value['usage'])

        choices = value.get('choices')
        if not isinstance(choices, list):
            raise ResponseError('invalid_response', '响应缺少 choices 列表。')

        for choice in choices:
            # 本实验只接受单条回答。
            if not isinstance(choice, dict) or choice.get('index', 0) != 0:
                raise ResponseError('invalid_response', '预期单条回答。')

            # 流式响应用 delta，普通响应用 message。
            message = choice.get('delta' if streaming else 'message', {})
            if not isinstance(message, dict):
                raise ResponseError('invalid_response', '消息结构不正确。')

            content = message.get('content')
            if content is not None:
                if not isinstance(content, str):
                    raise ResponseError('invalid_response', '本实验要求文本回答。')
                self.content.append(content)

            calls = message.get('tool_calls')
            if calls:
                if not isinstance(calls, list):
                    raise ResponseError('invalid_response', '工具请求结构不正确。')
                self.tools.extend(calls)

            reason = choice.get('finish_reason')
            if reason is not None:
                self.finish_reason = reason

    def dispatch(self):
        """处理一个完整的 SSE 事件（以空行分隔）。"""
        if not self.event:
            return

        raw = b'\n'.join(self.event)
        self.event.clear()

        # 服务发完数据后会发一条 data: [DONE]。
        if raw.strip() == b'[DONE]':
            self.done = True
            return

        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ResponseError('invalid_response', 'SSE 事件不是有效的 JSON。') from None

        self.events += 1
        self.consume(value, True)

    def feed(self, chunk):
        """喂入一块原始字节，按协议增量解析。"""
        self.bytes += len(chunk)

        # 4 MiB 上限：防止异常服务把内存撑爆。
        if self.bytes > 4 * 1024 * 1024:
            raise ResponseError('response_too_large', '响应超过 4 MiB 上限。')

        self.buffer += chunk

        # 普通 JSON 先全部缓存，等 finish() 时一次解析。
        if self.protocol != 'sse':
            return

        # SSE：按行处理。空行表示一个事件结束。
        while b'\n' in self.buffer and not self.done:
            line, self.buffer = self.buffer.split(b'\n', 1)
            line = line.rstrip(b'\r')
            if not line:
                self.dispatch()
            elif line.startswith(b'data:'):
                self.event.append(line[5:].lstrip(b' '))
            # 其它行（注释、心跳）不携带答案，直接忽略；
            # 总超时仍然由传输层负责。

    def finish(self):
        """响应读完后做最后校验，返回公开结果或抛错。"""
        if self.protocol == 'json':
            try:
                value = json.loads(self.buffer)
            except (ValueError, UnicodeError):
                raise ResponseError('invalid_response', '服务未返回有效 JSON；请检查响应协议。') from None
            self.consume(value, False)
        elif not self.done:
            # 流式连接结束了，却没收到 [DONE]，说明回答可能被截断。
            raise ResponseError('incomplete_response', '流式连接结束，但没有收到 [DONE]。')

        # 只有用量、没有正文，不算回答。
        if not ''.join(self.content).strip() and not self.tools:
            raise ResponseError('empty_response', '服务没有返回答案；只有用量记录也不算完成。')

        # 必须正常说完，而且本实验不接受工具调用。
        if self.finish_reason != 'stop' or self.tools:
            raise ResponseError('incomplete_response', '未收到完整的文本回答和 stop 完成标记。')

        return self.public()
