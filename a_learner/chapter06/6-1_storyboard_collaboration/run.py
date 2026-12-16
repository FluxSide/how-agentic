"""
实验 6-1 讲解版：两份分镜怎样接成一个故事

这个文件与 code/chapter06/6-1_storyboard_collaboration/run.py 的运行逻辑一致，
只增加了中文注释，并把原本比较紧凑的写法展开了一些，方便初学者逐行阅读。

它演示一个最小可用的“多成员协作”流程：
    1. 两位分镜成员并行工作，每人只写两镜；
    2. 把两份结果按顺序合并成一份完整方案；
    3. 一位审阅成员通读整份方案；
    4. 如果发现问题，只修改被点名的镜头，然后复审。

注意：“成员”不是三个不同的模型，而是同一个模型的三次独立调用，
靠指令区分角色。代码不依赖任何智能体框架。

运行方式（在本目录执行）：
    python run.py          # 预览：只打印输入和预算，不发请求、不花钱
    python run.py --run    # 真正调用模型

真正运行前需要设置三个环境变量：
    LLM_BASE_URL   模型接口根地址，例如 https://api.deepseek.com
    LLM_MODEL_ID   支持 JSON 输出的模型 ID
    LLM_API_KEY    模型服务的密钥
详细说明见 code/chapter06/shared/API.md。
"""

# argparse：解析命令行参数，例如 --run、--cut-note
import argparse
# ThreadPoolExecutor：线程池，用来让两位分镜成员同时工作
from concurrent.futures import ThreadPoolExecutor
# hashlib：生成 SHA-256 指纹，用来标记“这是哪一版方案”
import hashlib
# json：读写 JSON 文件、序列化请求材料
import json
# Path：用一种跨平台的方式处理文件路径
from pathlib import Path
# sys：修改模块搜索路径，以及把提示信息输出到 stderr
import sys
# uuid4：给每次运行生成一个随机目录名
from uuid import uuid4

# 把上一级的 shared 目录加入模块搜索路径。
# 这样下面才能直接 from chat import ...，而不需要安装成第三方包。
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'shared'))
from chat import Session, save  # noqa: E402  （放在路径设置之后导入是刻意的）

# 本文件所在目录：.../a_learner/chapter06/6-1_storyboard_collaboration
HERE = Path(__file__).resolve().parent

# 片场里已经锁定的早期方案。本次要修的 s02 → s03 交界就取自这里。
FIRST_CUT = HERE.parent / 'film_studio/examples/gudang/locked-plan-v1.json'


def original_cut():
    """从早期成片方案里，只取出第二镜和第三镜的动作。

    返回形如：{"s02": "……", "s03": "……"}
    为什么只取这两镜？因为这次要修的就是它们之间的接缝，
    把无关镜头也塞进上下文，只会让模型分心。
    """
    plan = json.loads(FIRST_CUT.read_text(encoding='utf8'))
    return {
        shot['id']: shot['action']
        for shot in plan['shots']
        if shot['id'] in ('s02', 's03')
    }


def show_cut(plan):
    """把“接缝”拆成五个字段并排打印，方便人眼检查。

    输出到 stderr（标准错误），把 stdout 留给最后那行 JSON，
    这样外部脚本仍然可以干净地解析运行结果。
    """
    shots = {shot['id']: shot for shot in plan['shots']}
    for label, value in [
        ('前组 · 第二镜的动作', shots['s02']['action']),
        ('前组 · 第二镜收在哪里', shots['s02']['end_state']),
        ('前组 · 怎样切出', shots['s02']['transition']),
        ('后组 · 第三镜从哪里接', shots['s03']['start_state']),
        ('后组 · 接下来发生什么', shots['s03']['action']),
    ]:
        print(f'{label}：{value}', file=sys.stderr)


def fingerprint(value):
    """给一份方案算 SHA-256 指纹。

    sort_keys=True 很关键：同样的内容无论字典键的顺序如何，
    都会得到同一个哈希，审阅意见才能稳定地绑定到“某一版方案”。
    """
    text = json.dumps(value, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def check_shots(value, expected):
    """校验成员交回来的分镜，必须“正好是分到的那几镜”。

    value    ：模型返回的 JSON 对象，里面应该有 shots 列表
    expected ：本次指派给该成员的镜头 id 列表，例如 ["s01", "s02"]

    这是整个实验的“契约层”：不靠模型自觉，靠代码强制。
    """
    shots = value.get('shots')

    # 第一个检查：镜头数量、顺序、范围都要完全一致。
    # 注意这里比较的是“列表相等”，不是“包含”：
    #   少交、多交、顺序错，都会被拒绝。
    if not isinstance(shots, list) or [s.get('id') for s in shots] != expected:
        raise ValueError('Return exactly the assigned shots, in order')

    # 第二个检查：每个镜头必须有四个非空字符串字段。
    # 空字段会让后面的合并和审阅拿到没有意义的内容。
    for shot in shots:
        for field in ('action', 'start_state', 'end_state', 'transition'):
            if not isinstance(shot.get(field), str) or not shot[field].strip():
                raise ValueError('Each shot requires ' + field)

    return shots


def check_review(value, ids):
    """校验审阅结论本身是否自洽。

    审阅返回的格式约定是：
        {"approved": true/false,
         "issues": [{"shot_id": "...", "problem": "...", "suggestion": "..."}]}
    """
    # 检查一：approved 必须真的是布尔值。
    # 用 type(...) is not bool 而不是 isinstance，是为了排除 1 和 0
    # （Python 里 bool 是 int 的子类，isinstance(1, bool) 为 False，
    #   但 type(1) is bool 也为 False 才是我们想要的严格判断）。
    if type(value.get('approved')) is not bool or not isinstance(value.get('issues'), list):
        raise ValueError('Review requires approved and issues')

    # 检查二：每条问题都必须指向真实存在的镜头，并且说清问题和建议。
    for issue in value['issues']:
        if issue.get('shot_id') not in ids or not all(
            isinstance(issue.get(k), str) and issue[k].strip()
            for k in ('problem', 'suggestion')
        ):
            raise ValueError('Issues must identify an existing shot, problem and suggestion')

    # 检查三： “通过” 与 “没有问题” 必须等价。
    # 否则模型可能写 approved=true 却列了五条问题，
    # 下游就不知道该不该返工。
    if value['approved'] != (len(value['issues']) == 0):
        raise ValueError('Approval and issue list disagree')

    return value


def workflow(brief, ask, emit):
    """协作主流程：分工 → 合并 → 审阅 → （必要时）定向修订 → 复审。

    参数：
        brief ：共同故事与约束（来自 brief.json，可能含 cut_note / previous_cut）
        ask   ：调用模型的函数，签名 ask(角色名, 指令, 材料) -> dict
        emit  ：保存产物的函数，签名 emit(文件名, 内容)
    """
    ids = [shot['id'] for shot in brief['shots']]

    # 先把镜头固定为四镜。
    # 原因：下面用 ids[0:2] 和 ids[2:4] 切片分工，
    # 如果 brief 被改成三镜或五镜，切片会悄悄错位，必须先拦住。
    if ids != ['s01', 's02', 's03', 's04']:
        raise ValueError('This exercise uses four shots: s01..s04')

    def draw(indices):
        """让一位成员写自己负责的两镜。

        indices 是一个左闭右开的区间，例如 (0, 2) 表示 ids[0:2]。
        """
        assigned = ids[indices[0]:indices[1]]

        # 材料里同时给两样东西：
        #   shared_story：完整故事，保证两组理解一致；
        #   assigned    ：只属于自己的镜头，限定交付范围。
        # 少了前者，接缝会对不上；少了后者，两边会互相覆盖。
        result = ask(
            '分镜' + str(indices[0] + 1),
            '根据共同故事细化指派镜头，返回 shots。每项包含 id, action, start_state, end_state, transition。'
            '保留故事顺序和结尾；transition说明与下一镜的连接或允许省略的动作。只交付指派范围。'
            '若有 cut_note，这是两组共同收到的剪辑约定。previous_cut 是待改的早期分镜。',
            {'shared_story': brief, 'assigned': assigned},
        )

        # 模型输出不可信，必须先校验再合并。
        return check_shots(result, assigned)

    # 两位成员并行工作：两个模型请求同时发出，等待时间不叠加。
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(draw, block) for block in [(0, 2), (2, 4)]]
        # 合并时按 futures 的“提交顺序”展开，结果永远是 s01 → s04。
        # 如果改用 as_completed，谁先返回谁排前面，镜头顺序就乱了。
        plan = {'shots': [shot for future in futures for shot in future.result()]}

    emit('plan-v1.json', plan)

    def review(candidate):
        """让审阅成员通读整份方案，返回带版本指纹的意见。"""
        value = check_review(
            ask(
                '统一审阅',
                '检查整份分镜是否遵守共同故事，重点检查跨成员接点、道具和揭晓时机。'
                '只审文字，不能宣称看过视频。返回 approved:boolean, issues:[{shot_id,problem,suggestion}]。'
                '若有 cut_note，具体核对第二镜的动作与结束状态、第三镜的开场能否兑现约定。'
                '若已经符合要求，直接通过；不要为了产生反馈而编造问题。',
                {'brief': brief, 'plan': candidate},
            ),
            ids,
        )
        # 把“意见”和“这一版方案”绑定起来。
        # 注意：**value 放在后面，如果模型自己返回了 plan_sha256，
        # 会覆盖我们算出的真实值。这是一个可以再收紧的小地方。
        return {'plan_sha256': fingerprint(candidate), **value}

    first = review(plan)
    emit('review-v1.json', first)

    # 首次审阅就通过：不返工，直接结束。整次运行只花 3 次请求。
    if first['approved']:
        return {'status': 'text_review_passed', 'revision_performed': False, 'final': plan}

    # 只挑出“被点名”的镜头。
    # 按 ids 的顺序筛，而不是按 issues 的顺序，保证输出稳定；
    # 同一个镜头被提多次也只算一次。
    targets = [sid for sid in ids if any(x['shot_id'] == sid for x in first['issues'])]

    # 只把被点名的镜头交给修订成员，并明确要求“不要改写其他镜头”。
    patch = ask(
        '局部修订',
        '依据审阅修订。只返回 requested 中的镜头，按其顺序提供完整字段；不要改写其他镜头。',
        {'brief': brief, 'plan': plan, 'review': first, 'requested': targets},
    )

    # 同样要校验：返回的必须正好是 targets，且字段齐全。
    revised = {shot['id']: shot for shot in check_shots(patch, targets)}

    # 合并时按原方案逐镜走：
    # 改过的用新版，没被点名的原样保留 —— 局部返工不会重写全局。
    final = {'shots': [revised.get(shot['id'], shot) for shot in plan['shots']]}

    emit('plan-v2.json', final)

    last = review(final)
    emit('review-v2.json', last)

    # 状态要诚实：复审仍不通过就记 needs_revision，
    # 不能因为“程序跑完了”就当成“审阅通过了”。
    return {
        'status': 'text_review_passed' if last['approved'] else 'needs_revision',
        'revision_performed': True,
        'changed_shots': targets,
        'final': final,
    }


def main():
    """解析参数、准备输入、调用主流程、保存结果。"""
    parser = argparse.ArgumentParser(description=__doc__)
    # --brief：换一份共同故事；默认用本目录的 brief.json。
    parser.add_argument('--brief', type=Path, default=HERE / 'brief.json')
    # --run：不加这个参数时只做预览，避免误触发计费。
    parser.add_argument('--run', action='store_true')
    # --output：指定输出目录；不指定就自动生成。
    parser.add_argument('--output', type=Path)
    parser.add_argument('--cut-note', metavar='TEXT',
                        help='给前后两组同一句剪辑约定，一起修改咕铛早期的第二、三镜交界')
    args = parser.parse_args()

    brief = json.loads(args.brief.read_text(encoding='utf8'))

    # 两种情况会注入“早期剪法”：
    #   1. 用默认 brief.json —— 任务本来就是修这个交界；
    #   2. 显式给了 --cut-note —— 说明仍在讨论同一处。
    # 如果用自定义 brief 且不给约定，就不注入，等于是自由创作新故事。
    if args.brief.resolve() == HERE / 'brief.json' or args.cut_note is not None:
        brief['previous_cut'] = original_cut()

    if args.cut_note is not None:
        # 空字符串约定没有意义，直接报参数错误。
        if not args.cut_note.strip():
            parser.error('--cut-note 需要填写想让两组共同遵守的剪辑约定')
        brief['cut_note'] = args.cut_note.strip()

    # 默认只预览，不调用模型，避免误触发计费。
    if not args.run:
        print(json.dumps(
            {'mode': 'preview', 'brief': brief, 'text_request_cap': 5, 'media_requests': 0},
            ensure_ascii=False, indent=2,
        ))
        return

    # 每次运行单独建目录，避免上一次的记录被覆盖。
    out = args.output or HERE / 'runs' / uuid4().hex[:10]

    # Session 负责：预算控制、发请求、校验 JSON、保存审计记录。
    # cap=5 正好覆盖最坏路径：2 次分镜 + 1 次审阅 + 1 次修订 + 1 次复审。
    # 注意它建在 try 外面：环境变量缺失或目录已存在时，这里会直接抛异常。
    session = Session(out, 5)
    save(out / 'brief.json', brief)

    try:
        result = workflow(brief, session.call, lambda name, value: save(out / name, value))
    except Exception as error:
        # 失败也要留下证据：记录错误类型和已经用掉的请求数。
        # 已经写下的 calls/ 记录不会删，方便排查停在了哪一步。
        save(out / 'summary.json', {
            'status': 'failed',
            'error_type': type(error).__name__,
            **session.usage(),
        })
        # from None 表示不打印原始异常链，终端只看到这句友善提示。
        raise SystemExit('Experiment stopped; partial artifacts and call records retained.') from None

    # 成功：把最终状态、改动镜头、用量和完整方案一起写入 summary。
    save(out / 'summary.json', {
        **result,
        **session.usage(),
        'boundary': 'Text storyboard only; requires human review and later inspection of real footage.',
    })

    show_cut(result['final'])

    # 最后一行是机器可读的 JSON，方便脚本继续处理。
    print(json.dumps(
        {'output': str(out), 'status': result['status'], **session.usage()},
        ensure_ascii=False,
    ))


if __name__ == '__main__':
    main()
