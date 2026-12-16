# 6-1 讲解版：两份分镜怎样接成一个故事

> 对应正文 6.2 节，代码位于 [`code/chapter06/6-1_storyboard_collaboration/`](../../code/chapter06/6-1_storyboard_collaboration/)。
> 这是一份读代码用的讲解文档：`README.md` 讲怎么跑，`TEACHING.md` 讲怎么观察，本文讲**为什么这样写**。

---

## 0. 先建立三个前提

1. **"成员"是逻辑角色，不是不同模型。** 两位分镜成员和一位审阅成员，都是同一个模型的三次独立调用，靠 `system` 指令区分职责。
2. **这是一个纯文字实验。** 不调用图片、视频接口，也不修改成片；输出是 JSON 分镜，最多再合成为文字方案。
3. **代码只有 130 行。** 真正复杂的是流程约束：怎么分工、怎么校验、怎么只改该改的地方。

---

## 1. 一分钟理解这个实验

《咕铛的厨房》里有一处早期剪辑：第二镜水壶冒着热气，下一镜餐罩已经摆好。观众没看到"倒水"这个关键动作，因为这一刀正好落在两位分镜成员的分工交界处。

实验让你写一句共同的剪辑约定（`--cut-note`），然后观察：

- 前一组（s01、s02）怎样收尾；
- 后一组（s03、s04）怎样接上；
- 审阅成员能否从**整份方案**里发现接缝问题；
- 发现问题后，能否只改被点名的镜头。

```mermaid
flowchart LR
    B["brief + cut_note"] --> W1["分镜1<br/>s01–s02"]
    B --> W2["分镜3<br/>s03–s04"]
    W1 --> M["合并 plan-v1"]
    W2 --> M
    M --> R{"统一审阅"}
    R -->|通过| E["结束<br/>3 次请求"]
    R -->|有 issues| P["局部修订<br/>只改点名镜头"]
    P --> R2["复审 plan-v2"]
    R2 --> E2["通过或待修改<br/>共 5 次请求"]
```

关键数字：**最坏 5 次文字请求**（并行 2 + 审阅 1 + 修订 1 + 复审 1），首次通过则只需 3 次。

---

## 2. 运行方式与产物

在 `code/chapter06/6-1_storyboard_collaboration/` 目录下：

```bash
# 预览：只打印 brief 和预算，不发请求
python run.py

# 真正运行：给两组同一句剪辑约定
python run.py --cut-note "观众要看见水流停下。下一镜直接从盖好的餐罩开始，杯面留到结尾。" \
              --run --output runs/my_storyboard
```

| 参数 | 作用 |
| --- | --- |
| `--brief` | 换一份故事，默认本目录 `brief.json` |
| `--run` | 真正调用模型；不加就是预览 |
| `--output` | 指定输出目录 |
| `--cut-note` | 给前后两组同一句剪辑约定 |

一次运行会产生：

| 文件 | 内容 |
| --- | --- |
| `brief.json` | 本次实际使用的故事与约定（含注入的 `previous_cut`） |
| `calls/01.json` … | 每次模型调用的输入、输出、用量、耗时 |
| `plan-v1.json` | 两组结果合并后的完整分镜 |
| `review-v1.json` | 绑定 `plan-v1` 哈希的审阅意见 |
| `plan-v2.json`、`review-v2.json` | 只有发生修订时才产生 |
| `summary.json` | 最终状态、改动镜头、用量、边界说明 |

---

## 3. 输入数据：`brief.json`

```json
{
  "title": "咕铛的厨房",
  "character": "戴高厨师帽的小鸟咕铛，外观和厨房场景保持一致。",
  "story": "主角郑重准备食物，倒热水，等待，最后揭开餐罩，里面却是一杯普通泡面。没有对白，靠动作讲清因果与反差。",
  "constraints": [
    "第二镜必须能看见水流和停止倒水",
    "第三镜餐罩保持关闭，不提前露出泡面",
    "第四镜从关闭状态开始揭罩",
    "倒水后允许省略放壶和摆盘，不要求所有镜头动作连续"
  ],
  "shots": [
    {"id": "s01", "purpose": "郑重准备", "seconds": 2},
    {"id": "s02", "purpose": "倒入热水", "seconds": 5},
    {"id": "s03", "purpose": "等待揭晓", "seconds": 3},
    {"id": "s04", "purpose": "揭开餐罩，看清泡面与得意反应", "seconds": 7}
  ]
}
```

注意 `shots` 里**只有目的和时长，没有动作**。具体动作要由两位成员在共同故事和约束下细化，这正是接缝容易出问题的地方。

### `previous_cut` 什么时候会被注入

| 运行方式 | 是否注入旧剪法 | 效果 |
| --- | --- | --- |
| 默认 `brief.json` | 是 | 任务就是修早期 s02→s03 交界 |
| 自定义 brief + `--cut-note` | 是 | 仍在讨论同一处交界 |
| 自定义 brief，不给 `cut-note` | 否 | 自由创作一个新故事 |

`previous_cut` 的形状是 `{"s02": "……", "s03": "……"}`，只取两镜的 `action`。

---

## 4. 代码地图

| 位置 | 函数 | 职责 |
| --- | --- | --- |
| [`run.py:1-13`](../../code/chapter06/6-1_storyboard_collaboration/run.py#L1-L13) | 头部 | 导入共享层、定位旧方案 |
| [`run.py:16-18`](../../code/chapter06/6-1_storyboard_collaboration/run.py#L16-L18) | `original_cut` | 从旧方案取出 s02/s03 的动作 |
| [`run.py:21-28`](../../code/chapter06/6-1_storyboard_collaboration/run.py#L21-L28) | `show_cut` | 把交界五个字段打印到 `stderr` |
| [`run.py:31-32`](../../code/chapter06/6-1_storyboard_collaboration/run.py#L31-L32) | `fingerprint` | 给方案算稳定哈希 |
| [`run.py:35-43`](../../code/chapter06/6-1_storyboard_collaboration/run.py#L35-L43) | `check_shots` | 校验"只交付指派镜头" |
| [`run.py:46-55`](../../code/chapter06/6-1_storyboard_collaboration/run.py#L46-L55) | `check_review` | 校验审阅结论自身一致 |
| [`run.py:58-96`](../../code/chapter06/6-1_storyboard_collaboration/run.py#L58-L96) | `workflow` | 分工 → 合并 → 审阅 → 修订 → 复审 |
| [`run.py:99-127`](../../code/chapter06/6-1_storyboard_collaboration/run.py#L99-L127) | `main` | 参数、预览、注入、落盘、容错 |
| [`shared/chat.py:30-104`](../../code/chapter06/shared/chat.py#L30-L104) | `Session` | 预算、消息格式、JSON 校验、审计 |
| [`shared/transport.py:31-98`](../../code/chapter06/shared/transport.py#L31-L98) | `complete` | HTTP 传输与三级超时 |

---

## 5. 逐段讲解

### 5.1 启动与共享层（`run.py:1-13`）

```python
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'shared'))
from chat import Session, save

HERE = Path(__file__).resolve().parent
FIRST_CUT = HERE.parent/'film_studio/examples/gudang/locked-plan-v1.json'
```

6-1 不安装第三方包，直接复用 `shared/chat.py`。`HERE` 用来定位本目录，`FIRST_CUT` 指向片场已经锁定的早期方案——也就是这次要修的"旧剪法"。

### 5.2 取出要修的交界（`run.py:16-18`）

```python
def original_cut():
    plan = json.loads(FIRST_CUT.read_text(encoding='utf8'))
    return {shot['id']: shot['action'] for shot in plan['shots'] if shot['id'] in ('s02', 's03')}
```

只保留 s02、s03 的 `action`。为什么不带全部四镜？因为问题只出在这一刀；把无关镜头塞进上下文，只会让模型分心。

### 5.3 打印交界（`run.py:21-28`）

```python
def show_cut(plan):
    shots = {shot['id']: shot for shot in plan['shots']}
    for label, value in [('前组 · 第二镜的动作', shots['s02']['action']),
                         ('前组 · 第二镜收在哪里', shots['s02']['end_state']),
                         ('前组 · 怎样切出', shots['s02']['transition']),
                         ('后组 · 第三镜从哪里接', shots['s03']['start_state']),
                         ('后组 · 接下来发生什么', shots['s03']['action'])]:
        print(f'{label}：{value}', file=sys.stderr)
```

它把"接缝"拆成五个可读字段并排打印。输出走 `stderr`，把 `stdout` 留给最后一行 JSON，方便外部脚本解析。

注意它假设最终方案里一定有 `s02`、`s03`——这与后面的"固定四镜"检查是配套的。

### 5.4 给方案算指纹（`run.py:31-32`）

```python
def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
```

`sort_keys=True` 让同样的内容无论键顺序如何都得到同一个哈希。审阅意见因此可以稳定地绑定到"某一版方案"，而不是"某一轮运行"。

### 5.5 校验分镜交付（`run.py:35-43`）

```python
def check_shots(value, expected):
    shots = value.get('shots')
    if not isinstance(shots, list) or [s.get('id') for s in shots] != expected:
        raise ValueError('Return exactly the assigned shots, in order')
    for shot in shots:
        for field in ('action', 'start_state', 'end_state', 'transition'):
            if not isinstance(shot.get(field), str) or not shot[field].strip():
                raise ValueError('Each shot requires ' + field)
    return shots
```

这是整个实验的"契约层"，做两件事：

1. **数量、顺序、范围都要完全一致。** 不是"包含"，而是列表相等。少交、多交、顺序错都直接失败。
2. **四个字段必须是非空字符串。** 空字符串或缺失字段会让后续合并、审阅拿到空内容。

| 返回（分到 s01、s02 时） | 结果 |
| --- | --- |
| `[s01, s02]` | 通过 |
| `[s02, s01]` | 报错：顺序不对 |
| `[s01, s02, s03]` | 报错：越界交付 |
| `[s01]` | 报错：少交 |
| `[s01, s02]` 但 s02 缺 `transition` | 报错：字段缺失 |

一句话：**"只交付指派范围"不靠提示词请求，靠这段代码强制。**

### 5.6 校验审阅结论（`run.py:46-55`）

```python
def check_review(value, ids):
    if type(value.get('approved')) is not bool or not isinstance(value.get('issues'), list):
        raise ValueError('Review requires approved and issues')
    for issue in value['issues']:
        if issue.get('shot_id') not in ids or not all(isinstance(issue.get(k), str) and issue[k].strip()
                for k in ('problem', 'suggestion')):
            raise ValueError('Issues must identify an existing shot, problem and suggestion')
    if value['approved'] != (len(value['issues']) == 0):
        raise ValueError('Approval and issue list disagree')
    return value
```

三个检查：

1. `approved` 必须真的是布尔值。用 `type(...) is not bool` 而不是 `isinstance`，是为了顺手排除 `1`、`0`（Python 里 `bool` 是 `int` 的子类）。
2. 每条 issue 必须指向存在的镜头，并且 `problem`、`suggestion` 都非空。
3. **"通过"与"没有问题"必须等价。** 否则模型可能写 `approved: true` 却列五条问题，下游无法判断该不该返工。

### 5.7 主流程 `workflow`（`run.py:58-96`）

#### （1）先固定任务边界

```python
ids = [s['id'] for s in brief['shots']]
if ids != ['s01','s02','s03','s04']:
    raise ValueError('This exercise uses four shots: s01..s04')
```

因为后面的切片写死为 `ids[0:2]`、`ids[2:4]`，必须先拦住被改坏的 brief，避免"镜头悄悄错位"这种最难排查的问题。

#### （2）单个成员怎样写两镜

```python
def draw(indices):
    assigned = ids[indices[0]:indices[1]]
    result = ask('分镜' + str(indices[0] + 1),
        '根据共同故事细化指派镜头，返回 shots。每项包含 id, action, start_state, end_state, transition。'
        '保留故事顺序和结尾；transition 说明与下一镜的连接或允许省略的动作。只交付指派范围。'
        '若有 cut_note，这是两组共同收到的剪辑约定。previous_cut 是待改的早期分镜。',
        {'shared_story': brief, 'assigned': assigned})
    return check_shots(result, assigned)
```

这里最容易看漏的一点：**材料给的是完整 `brief`，不是只给这两镜的 purpose。** 两位成员都要知道全局故事、角色和约束，只是交付范围被限定。没有共享上下文，接缝必然对不上。

#### （3）并行与合并

```python
with ThreadPoolExecutor(max_workers=2) as pool:
    futures = [pool.submit(draw, block) for block in [(0,2),(2,4)]]
    plan = {'shots': [s for future in futures for s in future.result()]}
```

- 两次模型请求**同时发出**，等待时间不叠加。
- 合并时按 `futures` 的**提交顺序**展开，所以结果永远是 s01→s04。如果改用 `as_completed`，先返回的组可能排到前面，顺序就乱了。
- 任一成员校验失败，异常会在 `future.result()` 处抛出，整个运行停止，不会带着半份方案继续。

#### （4）第一次审阅

```python
def review(candidate):
    value = check_review(ask('统一审阅',
        '检查整份分镜是否遵守共同故事，重点检查跨成员接点、道具和揭晓时机。'
        '只审文字，不能宣称看过视频。返回 approved:boolean, issues:[{shot_id,problem,suggestion}]。'
        '若有 cut_note，具体核对第二镜的动作与结束状态、第三镜的开场能否兑现约定。'
        '若已经符合要求，直接通过；不要为了产生反馈而编造问题。',
        {'brief': brief, 'plan': candidate}), ids)
    return {'plan_sha256': fingerprint(candidate), **value}
```

审阅拿到的是**整份方案**，而不是单个镜头。指令里有两句关键约束：

- "只审文字，不能宣称看过视频"——审阅成员看不到素材，不能越权判断画面。
- "不要为了产生反馈而编造问题"——避免模型为了显得有用而制造无意义的返工。

返回结果被加上 `plan_sha256`，把意见和版本绑定。

#### （5）通过分支

```python
first = review(plan)
emit('review-v1.json', first)
if first['approved']:
    return {'status': 'text_review_passed', 'revision_performed': False, 'final': plan}
```

首次通过就结束，`revision_performed=False`，整次运行只花 3 次请求。

#### （6）找出要改的镜头

```python
targets = [sid for sid in ids if any(x['shot_id'] == sid for x in first['issues'])]
```

按 `ids` 的顺序筛，而不是按 issues 的顺序，保证输出稳定；同一个镜头被提多次也只算一次。

#### （7）局部修订与合并

```python
patch = ask('局部修订',
    '依据审阅修订。只返回 requested 中的镜头，按其顺序提供完整字段；不要改写其他镜头。',
    {'brief': brief, 'plan': plan, 'review': first, 'requested': targets})
revised = {s['id']: s for s in check_shots(patch, targets)}
final = {'shots': [revised.get(s['id'], s) for s in plan['shots']]}
```

这段是"定向返工"的核心：

- 只把 `targets` 交给修订成员；
- `check_shots(patch, targets)` 要求**所有**被点名的镜头都返回，且字段齐全；
- 合并时按原方案逐镜走，改过的用新版，没被点名的原样保留。

**局部返工不会重写全局。** 这是多成员协作里最容易被忽略的一条。

#### （8）复审并如实记录

```python
emit('plan-v2.json', final)
last = review(final)
emit('review-v2.json', last)
return {'status': 'text_review_passed' if last['approved'] else 'needs_revision',
        'revision_performed': True, 'changed_shots': targets, 'final': final}
```

复审对 `final` 重新算哈希、重新审一次。通过记 `text_review_passed`，仍不通过就记 `needs_revision`——**不会把失败包装成成功**。即使没通过，`final` 仍会返回并落盘，方便你接着改。

### 5.8 `main`：参数、注入与落盘（`run.py:99-127`）

```python
parser.add_argument('--brief', type=Path, default=HERE/'brief.json')
parser.add_argument('--run', action='store_true')
parser.add_argument('--output', type=Path)
parser.add_argument('--cut-note', metavar='TEXT', ...)
```

几个关键行为：

- **默认预览**（`run.py:113-115`）：只打印 brief、`text_request_cap: 5`、`media_requests: 0`，不发请求，防止误触发计费。
- **注入旧剪法**（`run.py:107-112`）：默认 brief 或显式 `--cut-note` 时注入 `previous_cut`；空字符串约定会被 `parser.error` 拒绝。
- **独立输出目录**（`run.py:116-118`）：随机目录名 + `Session` 内 `exist_ok=False`，避免两次运行混在一起。
- **失败留证据**（`run.py:119-123`）：写 `summary.json`，记录错误类型和已用请求数，然后 `SystemExit`，不打印堆栈。
- **成功**（`run.py:124-127`）：summary 合并了 `result`，所以完整的 `final` 分镜也在里面；同时写入边界说明：`Text storyboard only; requires human review and later inspection of real footage.`
- **输出分流**：`show_cut` 走 `stderr`，最终状态 JSON 走 `stdout`。

---

## 6. 数据形状速查

### `plan-v1.json`

```json
{
  "shots": [
    {
      "id": "s01",
      "action": "咕铛把餐巾铺好，摆正杯子……",
      "start_state": "厨房台面干净，杯子在画面中央",
      "end_state": "杯子就位，水壶在右侧",
      "transition": "切到水壶特写"
    },
    {
      "id": "s02",
      "action": "提起水壶，向杯中倒入热水，水流停止后壶身回正",
      "start_state": "水壶在右侧，杯口敞开",
      "end_state": "杯中热气升起，水壶回到台面",
      "transition": "保持热气，可省略放壶动作"
    }
  ]
}
```

示例只展示前两镜，实际合并结果是完整的 s01–s04。

### `review-v1.json`

```json
{
  "approved": false,
  "issues": [
    {
      "shot_id": "s02",
      "problem": "结束状态没有交代水流停止，观众看不到倒水完成",
      "suggestion": "补一句水流收住、壶身回正"
    }
  ],
  "plan_sha256": "9f2c…"
}
```

### `summary.json`

```json
{
  "status": "text_review_passed",
  "revision_performed": true,
  "changed_shots": ["s02"],
  "requests": 5,
  "reported_total_tokens": 8123,
  "requests_with_unknown_usage": 0,
  "boundary": "Text storyboard only; requires human review and later inspection of real footage."
}
```

summary 里还包含完整的 `final` 分镜，这里省略。上面的 token 数是示意值，实际以运行结果为准。

---

## 7. 一次完整运行的调用轨迹

| 调用 | 角色 | 主要输入 | 输出 | 并行 |
| --- | --- | --- | --- | --- |
| `calls/01.json` | 分镜1 | 完整 brief + 指派 s01、s02 | 两镜分镜 | 与 02 并行 |
| `calls/02.json` | 分镜3 | 完整 brief + 指派 s03、s04 | 两镜分镜 | 与 01 并行 |
| `calls/03.json` | 统一审阅 | brief + 整份 plan-v1 | approved / issues | 否 |
| `calls/04.json` | 局部修订 | brief + plan + review + targets | 被点名镜头的新版 | 否（仅失败时） |
| `calls/05.json` | 统一审阅 | brief + plan-v2 | approved / issues | 否（仅失败时） |

首次通过时只有 01、02、03 三个文件；`plan-v2.json`、`review-v2.json` 不会出现。

---

## 8. 共享层：`Session` 与 `transport`

### 8.1 配置校验（`chat.py:36-48`）

`Session` 从环境变量读取 `LLM_BASE_URL`、`LLM_MODEL_ID`、`LLM_API_KEY`，三缺一直接报错。Base URL 还必须是 `http`/`https`，且不能带用户名、密码或 query，避免把密钥拼进地址。

### 8.2 预算硬上限（`chat.py:51-55`）

```python
with self.lock:
    if self.count >= self.cap:
        raise RuntimeError('Call budget exhausted')
    self.count += 1
```

计数在锁里自增。两个并行线程不会同时越过 `cap=5`。锁只保护计数与记录，HTTP 请求本身仍然是并行的。

### 8.3 消息与 JSON（`chat.py:56-68`）

- `system` = 角色指令 + `只返回一个 JSON 对象。`
- `user` = 材料对象的 JSON 字符串。
- 请求里开 `response_format: {"type": "json_object"}`，`max_tokens=1600`。
- `finish_reason` 必须是 `stop`，内容不能为空。
- `parse_object` 额外容忍一层 Markdown 代码围栏。

### 8.4 审计（`chat.py:58-98`）

每次调用先在 `calls/NN.json` 写入 `status: started`，请求后补上 `request`、`response`、`usage`，`finally` 再写耗时。即使进程中途崩溃，也至少留下"这次调用开始过"的记录。

出错时只记录错误类型、阶段和 HTTP 状态码，**不落响应体**，避免把可能含敏感信息的原文写进日志。

### 8.5 超时（`transport.py`）

`LLM_CONNECT_TIMEOUT`、`LLM_READ_TIMEOUT`、`LLM_TOTAL_TIMEOUT` 三级限制，默认 15 / 120 / 300 秒。总超时用一个定时器直接关闭 socket，并且**不自动重试**——失败就是失败，避免悄悄放大成本。

---

## 9. 设计要点

1. **共享目标、限定交付。** 每个成员看到完整故事，但只能改自己那两镜。没有共享上下文，接缝会对不上；没有交付边界，两边会互相覆盖。
2. **契约靠代码，不靠请求。** 提示词说"只返回指派镜头"只是请求；`check_shots` 才是保证。
3. **审阅看整体，修订看局部。** 审阅拿全量方案，修订只拿被点名的镜头，合并时保留其余部分。
4. **意见绑定版本。** `plan_sha256` 让"这条意见针对哪一版"有据可查。
5. **状态要诚实。** 复审不通过就记 `needs_revision`，不把"跑完了"当成"通过了"。
6. **成本可见。** 预览模式、5 次硬上限、完整调用记录，让一次实验的消耗可预期、可复查。

---

## 10. 边界与常见坑

| 现象 | 原因 |
| --- | --- |
| 文字审阅通过，但成片仍然看不懂 | 审阅只看文字，不能代替对真实素材的检查 |
| 环境变量缺失时直接打印堆栈 | `Session` 建在 `try` 外面（`run.py:117`），不会被下面的 `except` 接住 |
| Ctrl-C 后没有 `summary.json` | `except Exception` 不捕获 `KeyboardInterrupt` |
| 模型自己返回了 `plan_sha256` | `{'plan_sha256': ..., **value}` 里模型字段在后，会覆盖真实哈希 |
| 镜头对象多了额外字段 | `check_shots` 只校验必需字段，不拒绝额外键 |
| 改 brief 增加镜头后报错 | 代码硬编码四镜，切片逻辑也只支持 2+2 |
| 两次运行结果不同 | 模型有随机性；网页与素材也可能变化 |

---

## 11. 修改练习

1. **改结局**：把 `brief.json` 复制为 `my-brief.json`，改写 s04 的动作，再运行。
   提示：不给 `--cut-note` 时不会注入旧剪法，等于是新故事。

2. **改约定**：把 `--cut-note` 写成一句可以被画面核对的话，例如"杯子始终在画外，只看到水流和停止"。
   观察：哪些镜头被审阅点名，修订是否只动了这些镜头。

3. **改分工**：把 `[(0,2),(2,4)]` 改成 `[(0,1),(1,4)]`，同时修改四镜检查。
   观察：`show_cut` 仍然假设有 s02、s03，是否会出问题。

4. **加一轮修订**：最坏路径会变成 6 次请求，超过 `Session(out, 5)` 的预算。
   这是一个很好的练习：预算不是"建议"，而是硬约束。

---

## 12. 自测清单

- [ ] 能说清"成员"为什么是同一个模型的三次调用
- [ ] 能解释 `shared_story` 与 `assigned` 为什么要分开传
- [ ] 能说出 `check_shots` 拒绝的四种情况
- [ ] 能解释 `approved != (len(issues) == 0)` 在防什么
- [ ] 能说明为什么合并要按 `futures` 顺序而不是完成顺序
- [ ] 能指出"只改点名镜头"对应哪两行代码
- [ ] 能解释 `plan_sha256` 的作用
- [ ] 能说出首次通过与发生修订各自的请求次数
- [ ] 能说出这套流程不能保证什么

---

## 13. 延伸阅读

- [实验说明](../../code/chapter06/6-1_storyboard_collaboration/README.md)：怎么跑、看什么
- [教学指南](../../code/chapter06/6-1_storyboard_collaboration/TEACHING.md)：先预测交界，再对照审阅
- [文字模型配置](../../code/chapter06/shared/API.md)：环境变量与接口要求
- 下一个实验：[6-2 让剪辑成员接续修改与追问](../../code/chapter06/6-2_specialist_handoff/README.md)
