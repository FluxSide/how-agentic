"""
受控的 JSON 对话客户端（讲解版）

这个文件是 6-1 实验的“模型调用层”。它不关心分镜业务，
只负责把一次模型请求做得可控、可查：

    - 预算：最多调用几次，超过就拒绝；
    - 格式：要求模型只返回一个 JSON 对象；
    - 审计：每次请求的输入、输出、用量、耗时都落盘；
    - 安全：出错时不把可能含敏感信息的响应体写进日志。

与 code/chapter06/shared/chat.py 的逻辑一致，只增加了中文注释。
"""

import json
import os
import re
from pathlib import Path
import threading
import time
import urllib.error
import urllib.parse

# transport 负责真正的 HTTP 发送、超时控制和响应解码。
from transport import complete, settings, ResponseError


def save(path, value):
    """把 Python 对象以 UTF-8 JSON 写入文件，并自动创建父目录。

    indent=2 让文件适合人读；ensure_ascii=False 让中文保持原样，
    而不是变成 \\uXXXX。
    """
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(
        json.dumps(value, ensure_ascii=False, indent=2),
        encoding='utf8',
    )


def parse_object(content):
    """把模型返回的文本解析成一个 JSON 对象。

    模型有时会把 JSON 包在 Markdown 代码围栏里，例如：
        ```json
        {"shots": [...]}
        ```
    这里允许“恰好一层围栏”，其余情况仍然要求是合法 JSON。
    """
    text = content.strip()

    # fullmatch 要求整个字符串都匹配：只能是一个完整的代码块，不能是别的内容。
    fence = re.fullmatch(r'```(?:json)?\s*\n(.*?)\n```', text, re.DOTALL | re.IGNORECASE)
    if fence:
        text = fence.group(1)

    value = json.loads(text)
    if not isinstance(value, dict):
        raise ValueError('Expected a JSON object')
    return value


class Session:
    """一次实验的模型会话：管预算、发请求、记审计。"""

    def __init__(self, output, cap):
        self.output = Path(output)      # 本次运行的输出目录
        self.cap, self.count = cap, 0   # 最多允许多少次请求，以及已经用了几次
        self.lock = threading.Lock()    # 两个线程可能同时调用，计数要加锁
        self.records = []               # 每次调用的记录，最后用于汇总用量

        # 三个环境变量分别对应：接口根地址、模型 ID、密钥。
        # rstrip('/') 避免后面拼出 //chat/completions。
        self.base = os.environ.get('LLM_BASE_URL', '').rstrip('/')
        self.model = os.environ.get('LLM_MODEL_ID', '')
        self.key = os.environ.get('LLM_API_KEY', '')
        parsed = urllib.parse.urlsplit(self.base)

        # 三缺一就直接报错，避免运行到一半才失败。
        if not all((self.base, self.model, self.key)):
            raise ValueError('Configure LLM_BASE_URL, LLM_MODEL_ID and LLM_API_KEY')

        # 地址必须是 http/https，且不能把用户名、密码或 query 拼进去，
        # 防止密钥出现在不该出现的地方。
        if (parsed.scheme not in ('http', 'https') or not parsed.netloc
                or parsed.username or parsed.password or parsed.query):
            raise ValueError('Use an API base URL without credentials or query parameters')

        self.options = settings()  # 连接/读取/总超时、是否流式

        # exist_ok=False：输出目录已存在就报错，
        # 避免把两次运行的结果混在同一个目录里。
        self.output.mkdir(parents=True, exist_ok=False)

        # 把这次运行的配置也存下来，方便复现。
        save(self.output / 'config.json', {
            'base_url': self.base,
            'model': self.model,
            'call_cap': cap,
            'max_output_tokens': 1600,
            'automatic_retries': 0,
            'transport': self.options,
        })

    def call(self, role, instruction, material, *, as_json=True):
        """发起一次模型调用，返回解析后的结果（默认是 dict）。

        role        ：角色名，例如“分镜1”“统一审阅”，只用于记录和报错
        instruction ：系统指令，说明这个角色要做什么
        material    ：要交给模型的材料，会被序列化成 JSON 放进 user 消息
        as_json     ：是否要求模型只返回 JSON 对象
        """
        # 先在锁里判断预算并占一个名额。
        # 锁只保护计数，不保护 HTTP 请求本身，所以两个请求仍然可以并行。
        with self.lock:
            if self.count >= self.cap:
                raise RuntimeError('Call budget exhausted')
            self.count += 1
            number = self.count

        # 消息只有两条：
        #   system：角色指令（+ 强制 JSON 的提醒）
        #   user  ：材料。结构化 JSON 比一大段自然语言更不容易被误解。
        messages = [
            {'role': 'system', 'content': instruction + ('\n只返回一个 JSON 对象。' if as_json else '')},
            {'role': 'user', 'content': json.dumps(material, ensure_ascii=False)},
        ]

        # 审计记录先落一次盘，状态是 started。
        # 即使进程随后崩溃，也能看到“这次调用开始过”。
        record = {'call': number, 'role': role, 'messages': messages, 'status': 'started'}
        target = self.output / 'calls' / f'{number:02d}.json'
        save(target, record)

        start = time.monotonic()
        try:
            payload = {
                'model': self.model,
                'messages': messages,
                'max_tokens': 1600,
                'stream': self.options['stream'],
            }
            # 流式模式下要求服务在最后附上用量信息。
            if self.options['stream']:
                payload['stream_options'] = {'include_usage': True}
            # 让服务尽量按 JSON 对象返回。注意这只是“要求”，
            # 真正的校验仍然在下面做。
            if as_json:
                payload['response_format'] = {'type': 'json_object'}

            # 把请求内容也写进记录，再真正发送。
            record['request'] = payload
            save(target, record)

            body = complete(self.base + '/chat/completions', self.key, payload, self.options, record)

            record.update(response=body, usage=body.get('usage'))
            choice = body['choices'][0]

            # 模型必须正常说完。tool_calls、length 等等都不算本次要的完整文本。
            if choice.get('finish_reason') != 'stop':
                raise ValueError('Incomplete model response')

            content = choice['message']['content']
            if not isinstance(content, str) or not content.strip():
                raise ValueError('Empty model response')

            # 标记阶段，方便出错时知道是“内容校验”出的问题。
            record['phase'] = 'validating_content'
            result = parse_object(content) if as_json else content
            record['status'] = 'returned'
            record['phase'] = 'completed'
            return result

        except Exception as error:
            # 只记录错误类型、阶段和状态码，不保存响应体，
            # 避免把可能含敏感信息的原文写进日志。
            record.update(
                status='failed',
                error_type=type(error).__name__,
                error_code=(
                    error.code if isinstance(error, ResponseError)
                    else 'invalid_content' if record.get('phase') == 'validating_content'
                    else 'transport_error'
                ),
            )
            if isinstance(error, urllib.error.HTTPError):
                record['http_status'] = error.code
            elif isinstance(error, urllib.error.URLError):
                record['transport_error_type'] = type(error.reason).__name__

            # from None：不把底层异常链直接抛给用户，
            # 终端只看到这一句，详细信息去 calls/ 里查。
            raise RuntimeError(
                f'{role}: {record["error_code"]} ({record.get("phase")}); see saved call record'
            ) from None
        finally:
            # 无论成功失败，都补上耗时并写回记录。
            record['seconds'] = round(time.monotonic() - start, 3)
            save(target, record)
            with self.lock:
                self.records.append(record)

    def usage(self):
        """汇总本次运行的请求数和 token 用量。"""
        values = [r.get('usage') or {} for r in self.records]
        return {
            'requests': self.count,
            'reported_total_tokens': sum(v.get('total_tokens', 0) or 0 for v in values),
            'requests_with_unknown_usage': sum(v.get('total_tokens') is None for v in values),
        }
