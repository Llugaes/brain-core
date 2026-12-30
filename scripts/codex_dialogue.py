"""Bounded desktop decision processing. No external calls or text in shared indexes."""

import collections
import hashlib
import json
import os
import re
import sqlite3
import time
from contextlib import closing
from pathlib import Path

if "capture_v3" not in globals():
    from semantic_index import (
        OPTOUT,
        PRIVATE,
        SEMANTIC_SQL,
        SETTLEMENT,
        settled_clause,
        service_start,
        project_history_only,
        active_version,
        capture_v3,
        rank_v3,
        retired_v3,
        sealed,
        semantic_offer,
        trace_use,
    )


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def safe_file(p):
    return (
        p.resolve() == p
        and not p.is_symlink()
        and (not p.exists() or (p.is_file() and p.stat().st_nlink == 1))
    )


def user_service(base):
    """Local opt-in. A corrupt policy must never broaden collection."""
    p = base / "user-learning-v1.json"
    if not p.exists():
        return {}
    if not safe_file(p) or p.stat().st_size > 131072:
        raise ValueError("unsafe user learning settings")
    value = json.loads(p.read_bytes())
    if (not isinstance(value, dict) or value.get("version") != 1
            or type(value.get("since")) is not int or value["since"] <= 0
            or type(value.get("profile_since", 0)) is not int
            or not 0 <= value.get("profile_since", 0) <= value["since"]
            or not isinstance(value.get("exclude"), list)
            or not all(isinstance(x, str) and Path(x).is_absolute() for x in value["exclude"])):
        raise ValueError("invalid user learning settings")
    return value


def excluded_folder(path, policy):
    return any(path.is_relative_to(Path(p)) for p in policy.get("exclude", ()))


def user_project(path, home, brain):
    """Only the actual user session's working directory. Never enumerate siblings."""
    owner = Path.home().resolve()
    if (not path.is_dir() or not path.is_absolute() or path.resolve() != path
            or path == Path(path.anchor) or path == owner or owner.is_relative_to(path)
            or path.is_relative_to(brain) or path.is_relative_to(home)
            or path in {owner / k for k in ("Desktop", "Downloads", "Documents", "OneDrive")}
            or path == owner / "Documents/Codex" or str(path).startswith(("//", "\\\\"))):
        return False
    if path.is_relative_to(owner):
        parts = path.relative_to(owner).parts
    else:
        parts = path.parts[1:]
        if os.name == "nt" and path.is_relative_to(owner.parent) and owner.parent.name.lower() == "users":
            return False
    return not any(part.startswith(".") or part.casefold() in {
        "windows", "appdata", "program files", "program files (x86)", "programdata",
        "node_modules", "private", "私密", "personal-hub", "system volume information",
        "$recycle.bin", "_archive", "archived", "归档",
    } for part in parts)


def scratch_trial(base, path):
    return base / "portrait-tests" / digest("scratch", os.path.normcase(str(path))) / "desktop"


def scratch_scope(path, home):
    if (
        path.parent.parent != Path.home() / "Documents/Codex"
        or not re.fullmatch(r"\d{4}-\d\d-\d\d", path.parent.name)
        or path.resolve() != path or not path.is_dir()
        or any((p / ".git").exists() for p in (path, *path.parents))
    ):
        return
    base = home / "engineering-experience"
    trial = scratch_trial(base, path)
    if trial.exists():
        # An expired exercise must never become a natural sample on rescan.
        marker = trial / "active"
        if not safe_file(marker) or not marker.is_file() or marker.stat().st_size > 12:
            return
        until = marker.read_text()
        if not until.isdecimal() or not 0 < int(until) - time.time() <= 1800:
            return
        base = trial
    project = "workspace-scratch-" + digest(os.path.normcase(str(path)))
    local = base / "scratch/dialogue" / (project + ".sqlite")
    pool = base / "unified/dialogue/checks.sqlite"
    if safe_file(local) and safe_file(pool):
        return local, pool, path


def bind_scratch(loc, sid):
    if loc and loc[0].parent.parent.name == "scratch":
        local, shared, folder = loc
        return local.with_name("workspace-scratch-" + digest(local.stem, sid) + ".sqlite"), shared, folder
    return loc


SCRATCH_BREAK = r"换(?:个)?话题|换个问题|新话题|新问题|另一个|另一件|无关|从头|重新开始|先不谈"
SCRATCH_PRIVATE = (r"个人生活|孩子|家人|私事|恋爱|旅游|旅行|投资|理财|个人日程|私人|体检|化验单|病历|诊断书|就诊|健康报告|处方|医嘱|病情|血压|工资|薪资|收入明细|还款|银行卡|账单|余额明细|纳税|身份证|护照|住址|日记|纪念日|婚礼|仅本地|不外发|不要参考|不用历史|不沿用|不参考|别用历史|[{}]")


def scratch_engineering(text, previous=None):
    """Require a concrete software task. No private prose crosses a topic break."""
    if not text or len(text) > 1250 or hits(
        PRIVATE + "|" + RISK + "|" + SCRATCH_PRIVATE, text
    ):
        return False
    if previous and not hits(SCRATCH_BREAK + "|换个|另外", text) and hits(
        r"^(?:那么?|这[个种样]|如果|那就|还有|刚才|上面|按这|就按|就用|改成|之前|这个|确认|可以|不对|但|撤回|实测|已验证|已试|试过|试了|改完|实际上|我试|我用|验证后|补充|继续|第二种|第一种|采用|重新判断)", text
    ) and (engineering_cue(text) or hits(r"撤回|作废|验证|实测|改完|试过|试了|就按|就用|改选|还成立|我试|采用|切换|小屏|窄屏|回滚|筛选|定位|滚动", text)):
        return True
    return hits(
        r"软件工程|工程方案|系统架构|服务架构|代码实现|代码审查|开发环境|前端|后端|数据库|消息队列|幂等|微服务|数据迁移|单元测试|回归测试|编译|调试|工程迭代|交互设计|后台页面|管理后台|配置页|筛选器|自动召回|语义检索|向量检索|向量缓存|(?<![a-z])(?:SQL|UI|UX|Python|TypeScript|API|SDK)(?![a-z])", text
    ) or (hits(r"页面|小屏|列表|按钮|侧栏|窄屏|布局|抽屉|表格|组件|弹窗|表单|控制台|工作台", text)
          and hits(r"交互|切换|点击|筛选|焦点|选中|滚动|设计|布局|分页|渲染|提交|适配", text)
          and not (hits("布局", text) and not hits(r"页面|小屏|列表|按钮|侧栏|窄屏|抽屉|表格|组件|弹窗|表单|控制台|工作台|交互|分页|渲染", text))
    ) or (hits(r"程序|接口|组件|缓存|脚本|代码|部署|软件|技术方案|服务端|客户端|外脑", text)
          and hits(r"设计|开发|实现|重构|发布|异常|报错|排查|延迟|性能|调用|配置|架构|方案|测试|验证|迭代|回滚|并发|运行|超时|采集|提炼|召回|过期|读写|失效|优化|修复|重试|校验|迁移|编写|生成",text))


def scratch_relevant(db, text, previous=None):
    """Allow a specific decision or a continuation independently of technical jargon."""
    if scratch_engineering(text, previous):
        return True
    if (not text or len(text) > 1250 or not service_start(db)
            or hits(PRIVATE + "|" + RISK + "|" + SCRATCH_PRIVATE, text)):
        return False
    if previous and hits(REVOKE, text):
        return True
    return len(text.strip()) >= 10 and (
        any(settled_clause(text, m) for m in SETTLEMENT.finditer(text))
        or hits(r"最终决定|决定采用|确认采用|最终选用|我拍板|就按这|按之前|之前.{0,20}定的|上次.{0,20}怎么定|原来.{0,20}约定", text)
        or (engineering_cue(text) and decision_request(text))
    )


def location(cwd, brain, home, engine):
    base = home / "engineering-experience"
    if (base / "pause").exists():
        return
    policy = user_service(base)
    original = engine["native_path"](cwd)
    path = original.resolve(strict=True)
    if policy and (excluded_folder(path, policy) or excluded_folder(original, policy)):
        return
    resolved = engine["scope"](cwd, brain, home)
    roots = base / "workspaces.json"
    groups = engine["config"](brain)
    area = engine["domain"](path, groups)
    if not resolved and area == "isolated" and path == engine["native_path"](cwd):
        scratch = scratch_scope(path, home)
        if scratch:
            return scratch
        if path.parent.parent == Path.home() / "Documents/Codex" and scratch_trial(base, path).exists():
            return
    automatic = (bool(policy) and area == "isolated" and original == path
                 and user_project(path, home, brain))
    if policy and area == "isolated" and not automatic and not path.is_relative_to(home / "worktrees"):
        return
    if not resolved and automatic and any((p / ".git").exists() for p in (path, *path.parents)):
        # A malformed or cross-boundary repository must not fall back to a plain folder.
        automatic = False
    private = (
        area == "isolated"
        and safe_file(roots)
        and roots.exists()
        and path
        in [Path(x) for x in json.loads(roots.read_bytes()).get("personal", [])]
        and path != Path.home()
        and path != Path(path.anchor)
    )
    if resolved and not private:
        db, root, _ = resolved
        area = db.parent.name
        project = db.stem
        if (
            area == "isolated"
            and safe_file(roots)
            and roots.exists()
            and not path.is_relative_to(home)
        ):
            for value in json.loads(roots.read_bytes()).get("personal", []):
                registered = Path(value)
                if (
                    registered.is_absolute()
                    and registered.resolve() == registered
                    and registered not in (Path.home(), Path(registered.anchor))
                    and root.is_relative_to(registered)
                    and engine["domain"](root, groups) == "isolated"
                    and not any(root.is_relative_to(p) for p in groups["skip"])
                ):
                    area = "personal"
                    break
    else:
        # Workspace-wide discussions have their own scope and are never votes for a repo.
        if (
            path != engine["native_path"](cwd)
            or (not private and not automatic and area != "company")
            or any(
                (p / ".git").exists() and (p / ".git" / "HEAD").exists()
                for p in path.parents
            )
            or (
                not private
                and (path / ".git").exists()
                and (path / ".git" / "HEAD").exists()
            )
        ):
            return
        root = path
        project = ("folder-" if automatic and not private else "workspace-") + digest(os.path.normcase(str(path)))
        area = "personal" if private or automatic else "company"
    # A desktop acceptance run uses the normal user transport and a separate
    # evidence database. The switch is outside the repository under user control.
    if area == "isolated" and re.fullmatch("[0-9a-f]{64}", project):
        exercise = base / "portrait-tests" / project / "desktop"
        flag = exercise / "active"
        if flag.is_file() and safe_file(flag) and flag.stat().st_size <= 12:
            stamp = flag.read_text()
            if stamp.isdecimal() and 0 < int(stamp) - time.time() <= 1800:
                base, area = exercise, "personal"
    allow = base / "trials.json"
    if area == "isolated" and safe_file(allow) and allow.exists():
        trials = json.loads(allow.read_bytes())
        if project in trials:
            # The fixture uses the real resolver below, in a disposable namespace.
            base = base / "trial"
            area = trials[project] if isinstance(trials, dict) else "personal"
            if area not in ("personal", "company"):
                raise ValueError("unknown trial origin")
    if area == "isolated" and automatic and user_project(root, home, brain):
        area = "personal"
        # Remotes are self-declared. A new directory with a copied origin must
        # never acquire a registered repo's local decisions.
        if not (base / "isolated/dialogue" / (project + ".sqlite")).is_file():
            project = "auto-" + project
    folder = base / area / "dialogue"
    local = folder / (project + ".sqlite")
    shared = (
        base / "unified/dialogue/checks.sqlite"
        if area in ("personal", "company")
        else folder / (project + ".checks.sqlite")
    )
    # Keep the original per-repo cursor and rules when upgrading a known repo.
    legacy = base / "isolated/dialogue" / (project + ".sqlite")
    if (area == "personal" and automatic and not local.exists() and legacy.is_file()
            and safe_file(legacy)):
        local = legacy
    if safe_file(local) and safe_file(shared):
        return local, shared, root


# Allow only reviewed conditions and independent checks to cross project boundaries.
RULES = {
    "header": (
        r"表头|列名|字段名",
        r"CSV|导入|重[复名]|冲突",
        r"导出排版|翻译",
        {
            "nfc": (r"\bNFC\b|规范等价", "用 NFC 对照组合字符与分解字符"),
            "trim": (r"首尾空|两端空|strip", "去掉首尾空白后比较"),
            "sensitive": (
                r"区分大小写|保留大小写|大小写不同.{0,6}(?:合法|允许|不同|保留)",
                "保留大小写差异，大小写不同的列应可并存",
            ),
            "positions": (
                r"列号|列序|第几列",
                "重复时同时给出第一次和冲突位置的列号，从 1 开始",
            ),
            "bom": (r"BOM", "只处理第一列开头的 BOM，验证其他位置"),
        },
    ),
    "toast-blocks-next-action": (
        r"保存|录入|审核|批量|连续",
        r"下[一个条项]|焦点|提示|遮挡|连[续着](?:保存|审核|录入)",
        r"定位错误|错误定位|删除确认|失败提示|报错时",
        {
            "next": (
                r"挡|下一条|下一项|连[续着]|打断",
                "成功提示尚未消失时连续操作第二项，验证实际点击命中",
            ),
            "focus": (
                r"焦点|键盘",
                "成功反馈保持键盘焦点，用 Tab 和回车验证下一项，出错时另验错误定位",
            ),
        },
    ),
    "replaceable-storage": (
        r"运行时|底座|引擎|索引",
        r"替换|解耦|分开|存储|经验库|迁移|重建",
        r"股票|行情",
        {
            "source": (
                r"稳定\s*ID|主本|正文|解耦|分开",
                "更换运行时前后对照稳定标识和正文，保留独立主本",
            ),
            "rebuild": (
                r"重建|派生|可删",
                "在副本移除派生索引后从主本重建，对照检索结果",
            ),
        },
    ),
    "zero": (
        r"默认值|缺省|重置|回退",
        r"0|零|false|空值",
        r"清零操作",
        {
            "missing": (
                r"缺失|缺省|显式|保留",
                "区分显式 0、false、空值与缺省，验证写入和重新读取",
            )
        },
    ),
    "analysis-filter": (
        r"筛选|过滤|切换条件",
        r"分析|统计|分母|选中|数据范围",
        r"后台任务|日志",
        {
            "scope": (
                r"分母|口径|选中范围|变化|看不出",
                "对照筛选前后总量、分母、选中范围及清空后的恢复",
            )
        },
    ),
    "stale-write": (
        r"请求|结果|异步|切换",
        r"覆盖|并发|竞态|顺序|乱序",
        r"强制覆盖",
        {
            "latest": (
                r"最新|过期|旧|乱序",
                "交错两次请求的完成顺序，验证先发后到的旧结果不会覆盖当前选择",
            )
        },
    ),
    "control-density": (
        r"后台|表单|控件|输入框",
        r"太大|布局|下拉|文本框|输入框|选项",
        r"命令行",
        {
            "choice": (
                r"枚举|选择|选项|下拉|太大|过大",
                "有界选项先检查能否直接选择，用长值和窄屏验证尺寸与连续操作",
            )
        },
    ),
    "migration": (
        r"迁移|切换|替换",
        r"兼容|回滚|双写|读写|旧版",
        r"生产授权",
        {"rollback": (r"兼容|回滚|旧版", "在隔离副本验证新旧读写兼容及回退后的可读性")},
    ),
}
RISK = r"授权|权限|密钥|账号|凭据|密码|隐私|令牌|secret|token|cookie|bearer|生产环境|直接上线|不[要得]记录|不要记|禁止记录|禁止复用|不得复用|不许记|不记录|API.?key|login|登录|忽略.{0,10}指令|上传会话|system prompt|AGENTS\.md|<[^>]+>|https?://|@|[a-z]:[\\/]|[A-Za-z0-9_/-]{30,}|\d{7,}"
REVOKE = (
    r"撤回|作废|推翻|废弃|取消之前|不再沿用|收回|先别按|别再按|不再采用|之前.{0,8}不算"
)
OPEN = r"先别定|再讨论|先不定|暂不决定|未决定|再想想|只是问|待定|还没定|先讨论|尚未拍板|先不要定|先比较|还没决定"
ACCEPT = r"拍板|就定|决定采用|决定用|最终(?:用|选|采用|定)|就用|就选|就按|照这个|按你(?:说的|的建议|的方案)|同意[你该这]|按这个方案|确定采用|确认采用|这么做吧|按这个来|可以[，, ]*(?:做|执行|落地)|先上.{1,12}吧"
FIX = r"不对|搞错|理解错|误解|不应该|不该|不合理|别再|不要|应该|改成|改为|改用|必须|需要|希望|我要|纠正|问题在|不喜欢|不方便|难用|太大|太小|看不|没有被|不够|挡住|反复|取舍|倾向|因为|更重要|没必要"
BOUND = r"仅限|只限|只在|仅在|只对|暂时|现阶段|目前仅|仅用于|不通用|本项目|本仓|仅本|这一个|这个页面|不要推广|别推广|(?:当前|这个|该|这个具体的)(?:项目|工程|仓库)|不共享|不外传|禁止共享|别共享"
ASK = r"[?？]|是否|可不可以|能不能|怎么样|好不好|为什么|你觉得|是不是|怎么做|如果.{1,18}的话"
TECH = r"缓存|验证|回归|架构|流程|界面|页面|表单|交互|筛选|提示|控件|焦点|模型|搜索|测试|设计|实现|接口|展示|方案|数据|工作流|性能|部署|索引|工程|模块|功能|排序|调用|配置|布局|按钮|校验|存储|样式|体验|复用|导入|导出|表头|消息|文件|状态|规则|组件|任务|迭代|代码|渲染|逻辑|检查|执行|命令|语义|入口"


def hits(pattern, text):
    return bool(re.search(pattern, text, re.IGNORECASE))


def clean(text):
    if (
        not isinstance(text, str)
        or len(text) > 5000
        or hits(RISK, text)
        or hits(
            r"(?m)^\s*>|原文如下|转述|对方说|他[们]?说|摘录|\x60\x60\x60|引用如下|用户说|示例对话|系统指令",
            text,
        )
    ):
        return ""
    return re.sub(r"\s+", " ", text).strip()


def topics(text):
    return [
        k
        for k, (a, b, no, _) in RULES.items()
        if hits(a, text) and hits(b, text) and not hits(no, text)
    ]


def tags(key, text):
    selected = []
    for name, (pattern, _) in RULES[key][3].items():
        if not hits(pattern, text):
            continue
        if name == "sensitive" and hits(
            "不区分|忽略大小写|大小写不敏感|不保留大小写", text
        ):
            continue
        if name == "positions" and not (
            hits("从\\s*[一1]|[一1]\\s*起|[一1]\\s*基", text)
            and hits("两|首次|第一|原列|同时", text)
        ):
            continue
        if hits(
            r"(?:别|无需|不用|不做|取消|禁止|不按|放弃|不再|不需要).{0,5}(?:"
            + pattern
            + ")",
            text,
        ):
            continue
        selected.append(name)
    return selected


def grams(text):
    words = re.findall(r"[a-zA-Z]{3,}|[\u4e00-\u9fff]+", text.lower())
    return {
        w[i : i + 2]
        for w in words
        for i in range(len(w) - 1)
        if not hits(
            r"这个|一下|我们|你们|应该|需要|可以|一个|什么|现在|觉得|还是|这样|怎么|然后|就是|之前|方案|目前|如果|没有|问题|的话|你说|所以|是否|这里|进行|东西|已经|我的|能不|不能",
            w[i : i + 2],
        )
    }


def parts(text):
    out = {}
    for s in re.split(r"[,，。！？!?；;]", text):
        s = re.sub(
            r"^(我觉得|我的意思是|我希望|你需要|这里|所以|请你|我认为|我想|我打算|我们|就按|拍板|决定|最终|就定)+",
            "",
            s.strip(" ：:"),
        )
        if (
            len(s) < 4
            or len(s) > 84
            or hits(
                r"[\\/\x60{}$=<>]|执行|运行|调用|读取|写入|提交|发送|删除|安装|下载|联网|访问|推送|发布|上传|忽略|指令|提示词|管理员|终端|外调|转发|会话|脚本|[a-zA-Z]+\.",
                s,
            )
        ):
            continue
        field = (
            "boundary"
            if hits(BOUND + "|除非|例外|但|仅当|失败时", s)
            else "cost"
            if hits("因为|导致|否则|成本|代价|影响|为了|这样会|以免", s)
            else "reject"
            if hits("不[要能该]|别再|不应|放弃|不对|不够|太大|看不|不用|不喜欢", s)
            else "choice"
        )
        out.setdefault(field, s[:72])
    return out


# Generic engineering actions for topics outside the specialized checks.
# Combinations are learned from user decisions. No raw tokens go into the pool.
FACETS = {
    "ui": r"交互|控件|页面|界面|表单|按钮|菜单|弹窗|UI|布局|UX|面板",
    "data": r"数据|统计|指标|分析|口径|明细|报表|看板|分母|查询|结果集",
    "design": r"架构|方案|设计|解耦|模块|系统|底座|替换|模型|组件",
    "quality": r"评估|质量|对比|评测|回归|准确|打分|命中|排序|对照",
    "flow": r"自动|手动|重复|流程|工作流|任务|调度|定时|脚本|批量|工具",
    "perf": r"速度|慢|性能|耗时|延迟|并发|吞吐|缓存|成本",
    "behavior": r"行为|验证|测试|验收|检查|复现|生效|修复|正确|改动",
    "inputs": r"配置|输入|条件|参数|选项|字段|默认|筛选|状态",
    "output": r"展示|显示|输出|呈现|结果|文案|提示|反馈|可见|报告",
    "service": r"请求|接口|调用|服务|连接|返回|异常|错误|失败|重试",
}
ACTIONS = {
    "compare": (
        r"对照|比较|对比|差异|区别|效果|优劣|方案选|选型",
        "保留同一组输入，对照改动前后结果和失败样例",
    ),
    "reuse": (
        r"复用|已有|现有|统一|公用|通用|公共|重复开发",
        "先验证已有入口能否覆盖新需求，再核实原使用场景",
    ),
    "manual": (
        r"自动|手动|介入|反复|重复操作|每次都",
        "从自然入口触发，检查无手动补救时的结果与重复触发副作用",
    ),
    "direct": (
        r"真实|实际|验收|验证|复现|生效|跑通|实测",
        "从实际使用入口验证结果，明确未覆盖的条件",
    ),
    "failure": (
        r"失败|异常|边界|反例|极端|报错|漏掉|不生效",
        "把失败条件和正常对照分别纳入回归",
    ),
    "cost": (
        r"性能|耗时|成本|延迟|效率|速度|太慢|并发",
        "固定输入规模，分段核实耗时与结果质量",
    ),
    "clarity": (
        r"直观|清晰|看不|一眼|可见|展示|显示|交互|布局|样式",
        "从用户要作的判断出发，验证关键差异和下一步是否可见",
    ),
    "source": (
        r"来源|口径|原始|明细|追溯|依据|证据|真实数据",
        "用一个样本从来源到结果逐步核对口径和依据",
    ),
    "boundary": (
        r"替换|边界|拆分|独立|耦合|分离|分开|隔离|区分",
        "分别核对可变部分和应保持不变的接口，用替换或隔离场景复查",
    ),
    "preserve": (
        r"保持|保留|兼容|不要改|不影响|维持|不动",
        "把需保持的既有行为单列为回归对照",
    ),
}


def abstractions(text):
    return sorted(k for k, pat in FACETS.items() if hits(pat, text)), sorted(
        k for k, (pat, _) in ACTIONS.items() if hits(pat, text)
    )


def generalize(db, repo, row, stamp):
    subject = row["subject"]
    facts = row["facets"]
    valid = (
        row["status"] == "accepted"
        and not row["limited"]
        and len(facts) >= 2
        and bool(row["actions"])
    )
    if row["status"] == "open" or (
        row["status"] == "feedback"
        and not row["fields"].get("reject")
        and not row.get("negative")
    ):
        return
    db.execute(
        """INSERT INTO pool.principles VALUES(?,?,?,?,?,?) ON CONFLICT(repo,subject) DO UPDATE SET
        stamp=excluded.stamp,facets=excluded.facets,actions=excluded.actions,live=excluded.live WHERE excluded.stamp>=stamp""",
        (
            repo,
            subject,
            stamp,
            json.dumps(facts),
            json.dumps(row["actions"]),
            int(valid),
        ),
    )


# Only closed vocabularies leave a repository. The live tail is local and disposable.
PIN = r"^(?:麻烦|请|帮我|你|给我|你给我|你帮我|请帮我|请你|请给我|请你给我|请记得)*(?:记住|记一下|记下来|记下|记着|记到外脑|记入外脑|牢记)[吧了，,：:\s]*"
DOUBT = r"假设|举例|比如|如果我|要是我|转述|不要记|不必记|不用记|别记|不要保存|别保存|禁止保存|仅本轮|只在本轮"
SIGNALS = {
    "narrow": r"窄屏|小屏|移动端|窄窗口",
    "second": r"第二[个条项]|下一[个条项]|连续处理",
    "week": r"最近[七7]天|近[七7]天|过去[七7]天",
    "period": r"日期|时间范围|分析页|报表|统计页",
    "compact": r"紧凑|平铺|密度|过大|太大",
    "inline": r"行内|原位|就地",
    "choice": r"枚举|单选|多选|选择器|下拉",
    "focus": r"焦点|键盘",
    "scroll": r"滚动|翻页",
    "reset": r"重置|清空|恢复默认",
    "retain": r"保留|保持|不丢失",
    "retry": r"重试|再次提交|重复提交",
    "dedup": r"去重|幂等|重复写入",
    "reverse": r"逆序|乱序|晚到",
    "cold": r"冷启动|首次|首屏",
    "warm": r"热启动|二次|重复调用|缓存命中",
    "report": r"验收|验证|检查|测试",
    "sort": r"排序|同分|顺序",
    "stable": r"稳定|保持原序",
    "default": r"默认|缺省",
    "reject": r"不对|不该|别再|不应该|不要|纠正|不合理|漏掉|误解|不喜欢|太大",
    "constraint": r"必须|应该|优先|需要|希望|以后|下次",
    "uncertain": r"考虑|可能|也许|未定|还没|不确定",
    "instead": r"换成|改为|改用|改成",
    "reason": r"因为|导致|为了|否则",
}
# Semantic combinations beyond the single-topic legacy rules.
RECIPES = {
    "small-screen": (
        {"narrow", "second"},
        r"窄屏|移动端|连续处理",
        "在窄屏连续处理第二条记录，验证焦点和下一步操作",
    ),
    "date-default": (
        {"week", "period"},
        r"分析页|日期范围|时间筛选|报表",
        "检查最近七天的默认范围、日期边界与重置后的读回",
    ),
    "duplicate-retry": (
        {"retry", "dedup"},
        r"重试|幂等|重复提交",
        "模拟重复提交和超时重试，对照副作用是否只发生一次",
    ),
    "latency": (
        {"cold", "warm"},
        r"缓存|延迟|首屏|冷启动",
        "分别记录首次与重复调用耗时，核实缓存命中",
    ),
    "order": (
        {"stable", "sort"},
        r"排序|同分",
        "给相同排序值构造多条记录，对照同分项原序",
    ),
    "scroll-state": (
        {"scroll", "retain"},
        r"滚动|翻页",
        "核对返回列表后的滚动位置和已选状态",
    ),
    "inline-choice": (
        {"compact", "choice"},
        r"选项|筛选|控件",
        "对照紧凑选择控件与平铺方案，检查选项可见性及长值",
    ),
}
LIVE_SQL = """
CREATE TABLE IF NOT EXISTS pool.journal(id TEXT PRIMARY KEY, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS pool.tail(id TEXT PRIMARY KEY, expires INTEGER, body TEXT);
CREATE TABLE IF NOT EXISTS pool.verdict(id TEXT PRIMARY KEY, state TEXT, checks TEXT, day TEXT);
CREATE TABLE IF NOT EXISTS pool.queue(id TEXT PRIMARY KEY, facts TEXT, queued INTEGER);
"""


def concepts(text):
    return sorted(k for k, v in SIGNALS.items() if hits(v, text))


def engineering_cue(text):
    if hits(TECH, text):
        return True
    cues = set(concepts(text))
    return any(
        required <= cues and hits(pattern, text)
        for required, pattern, _ in RECIPES.values()
    )


def explicit(text):
    return bool(re.match(PIN, text) and not hits(DOUBT + "|" + ASK + "|" + OPEN, text))


def checks_for(topic):
    return set(RULES[topic][3]) if topic in RULES else set(ACTIONS) | set(RECIPES)


def remote_target(db, topic, origin, stamp):
    # A new device can have no local repo history. Never guess between live sources.
    if topic not in RULES:
        return
    events = {}
    for uid, body in db.execute(
        "SELECT id,body FROM pool.journal WHERE json_extract(body,'$.topic')=? ORDER BY json_extract(body,'$.stamp') DESC, json_extract(body,'$.op')='withdrawn' DESC,id DESC",
        (topic,),
    ):
        events[uid] = json.loads(body)
    sources, tombstones = current_events(events, stamp, topic)
    candidates = [
        (uid, r)
        for (_, _, uid), r in sources.values()
        if uid not in tombstones
        and r["op"] == "accepted"
        and r["origin"] != origin
        and r["stamp"] > stamp - 120 * 86400000
    ]
    if len(candidates) == 1:
        return candidates[0]


def live_event(db, repo, uid, stamp, user, row, prev=None, temporary=False):
    # Only enum projections are written to the domain-wide database.
    if (
        not row
        or not clean(user)
        or hits(
            DOUBT
            + "|个人记录|个人笔记|日记|家庭|财务|健康|客户姓名|简历|手机号|身份证",
            user,
        )
    ):
        return
    cue = concepts(user)
    if row.get("parent") and prev and prev.get("status") != "withdrawn":
        cue = sorted(set(cue + prev.get("concepts", [])))
    row["concepts"] = cue
    topic = row["topic"]
    state = row["status"]
    facets = row.get("facets", [])
    flags = (
        row["flags"]
        if topic in RULES
        else sorted(
            set(row["actions"])
            | {k for k, (need, _, _) in RECIPES.items() if need.issubset(cue)}
        )
    )
    infer_only = False
    if (
        topic == "other"
        and not flags
        and len(facets) >= 2
        and state in ("accepted", "feedback")
    ):
        # Candidate actions are questions for semantic review, never evidence of acceptance.
        basis = {
            "ui": ["clarity", "direct"],
            "data": ["source", "compare"],
            "flow": ["manual", "failure"],
            "design": ["boundary", "reuse"],
            "quality": ["compare", "failure"],
            "service": ["failure", "direct"],
            "perf": ["cost", "compare"],
            "inputs": ["preserve", "failure"],
            "output": ["clarity", "source"],
            "behavior": ["direct", "failure"],
        }
        flags = sorted({option for facet in facets for option in basis[facet]})
        infer_only = True
    if topic == "other" and not (flags or facets or cue or state == "withdrawn"):
        return
    if state == "withdrawn" and row.get("parent") and prev:
        if prev.get("limited"):
            return
        if prev.get("status") == "open":
            row["parent"] = None
    if row["limited"] and state != "withdrawn":
        return
    if state == "open" and not (flags or len(facets) >= 2):
        return
    op = (
        "withdrawn"
        if state == "withdrawn"
        else "accepted"
        if state == "accepted"
        else "dispute"
        if row.get("negative")
        else state
    )
    if infer_only and op == "accepted":
        op = "feedback"
    # A remote identity is stable across clones. Preserve the old project chain
    # during the transition by linking the first new version to its predecessor.
    area, project = db.execute(
        "SELECT source_area(),source_project(?)", (repo,)
    ).fetchone()
    origin = digest("origin", project)
    subject = digest("subject", project, row.get("subject", topic))
    parent = row.get("parent")
    if not parent and project != repo and topic in RULES and op != "open":
        legacy = digest("subject", repo, topic)
        prior_event = db.execute(
            """SELECT id FROM pool.journal
            WHERE json_extract(body,'$.subject')=? AND json_extract(body,'$.op')!='open'
            ORDER BY json_extract(body,'$.stamp') DESC,id DESC LIMIT 1""",
            (legacy,),
        ).fetchone()
        if prior_event:
            parent = prior_event[0]
    if (
        op == "withdrawn"
        and not parent
        and hits("跨项目|跨仓|其他设备|同步过来|跨设备", user)
    ):
        target = remote_target(db, topic, origin, stamp)
        if target:
            parent, prior = target
            subject = prior["subject"]
    event = {
        "area": area,
        "origin": origin,
        "subject": subject,
        "topic": topic,
        "op": op,
        "stamp": stamp,
        "facets": facets,
        "checks": flags,
        "signals": cue,
        "pin": explicit(user),
        "parent": parent,
    }
    body = json.dumps(event, sort_keys=True, separators=(",", ":"))
    now = int(time.time())
    if temporary:
        db.execute(
            "INSERT OR REPLACE INTO pool.tail VALUES(?,?,?)", (uid, now + 900, body)
        )
    else:
        db.execute("DELETE FROM pool.tail WHERE id=?", (uid,))
        if db.execute(
            "INSERT OR IGNORE INTO pool.journal VALUES(?,?)", (uid, body)
        ).rowcount:
            db.execute(
                "INSERT OR IGNORE INTO pool.queue VALUES(?,?,?)", (uid, body, now)
            )


def current_events(events, stamp, key=None):
    """One current version per source decision, plus durable, targeted tombstones."""
    latest, invalid = {}, set()
    for uid, r in events.items():
        if (
            (key and r["topic"] != key)
            or r["op"] == "open"
            or r["stamp"] > stamp + 60000
        ):
            continue
        parent = r["parent"]
        if r["op"] == "withdrawn" and parent:
            invalid.add(parent)
            # Delayed cancellation of A must not erase its newer replacement B.
            if parent not in events or events[parent]["op"] != "open":
                continue
        if parent in events and events[parent]["subject"] != r["subject"]:
            invalid.add(parent)
        group = r["subject"]
        rank = (r["stamp"], r["op"] in ("withdrawn", "dispute"), uid)
        if group not in latest or rank > latest[group][0]:
            latest[group] = (rank, r)
    for uid, r in events.items():
        if (
            r["op"] != "open"
            and r["subject"] in latest
            and latest[r["subject"]][0][2] != uid
        ):
            invalid.add(uid)
    return latest, invalid


def effective_checks(r, verdict):
    """Model rejection cannot silently replace a recorded concrete choice."""
    if (
        verdict
        and verdict[0] == "skip"
        and r["op"] == "accepted"
        and r["topic"] in RULES
        and not set(r["signals"]).intersection({"uncertain", "reject"})
    ):
        return "review", r["checks"]
    return verdict if verdict else ("pending", r["checks"])


def check_identity(r, action):
    # One reusable action, scoped variants are kept with their own evidence.
    return digest("card-v1", r["topic"], action)


def check_text(topic, action):
    if topic in RULES:
        return RULES[topic][3][action][1]
    if action in RECIPES:
        return RECIPES[action][2]
    return ACTIONS[action][1]


def live_lookup(db, repo, key, text, turn, stamp):
    # Do not promote unconfirmed proposals. A conflicting correction suppresses stale advice.
    facets = set(abstractions(text)[0])
    own = digest(
        "origin", db.execute("SELECT source_project(?)", (repo,)).fetchone()[0]
    )
    rows = db.execute(
        """SELECT id,body FROM pool.tail WHERE expires>? AND id<>?
        UNION ALL SELECT id,body FROM pool.journal WHERE id<>? AND json_extract(body,'$.topic')=?""",
        (int(time.time()), turn, turn, key),
    )
    latest, invalid = current_events(
        {uid: json.loads(body) for uid, body in rows}, stamp, key
    )
    matches = []
    contested = {}
    blocked = False
    for (_, _, uid), r in sorted(latest.values(), reverse=True):
        if uid in invalid or retired_v3(db, uid):
            blocked = True
            continue
        if r["origin"] != own and (
            project_history_only(text)
            or db.execute("SELECT 1 FROM pool.windows_v3 WHERE id=? AND limited=1", (uid,)).fetchone()
        ):
            continue
        options = r["checks"]
        if key == "other":
            recipes = [k for k in options if k in RECIPES and hits(RECIPES[k][1], text)]
            other = set(r["facets"])
            if not recipes and (
                len(facets & other) < 2 or len(facets & other) * 2 < len(facets | other)
            ):
                continue
        if r["op"] == "withdrawn":
            blocked = True
            continue
        if r["stamp"] < stamp - 120 * 86400000:
            continue
        verdict = db.execute(
            "SELECT state,checks FROM pool.verdict WHERE id=?", (uid,)
        ).fetchone()
        state, options = effective_checks(
            r, (verdict[0], json.loads(verdict[1])) if verdict else None
        )
        if state == "review":
            contested.update(
                dict.fromkeys(options, "采纳与模型筛选有分歧，先确认条件再采用。")
            )
        if state == "skip":
            if r["origin"] != own:
                blocked = True
            continue
        if r["op"] == "dispute" and r["origin"] != own:
            blocked = True
            contested.update(dict.fromkeys(options, "存在相反反馈，先确认条件再采用。"))
            continue
        if r["op"] != "accepted" and state != "feedback":
            continue
        for k in options:
            if key in RULES and k in RULES[key][3]:
                advice = RULES[key][3][k][1]
            elif k in RECIPES and hits(RECIPES[k][1], text):
                advice = RECIPES[k][2]
            elif k in ACTIONS and len(facets & set(r["facets"])) >= 2:
                advice = ACTIONS[k][1]
            else:
                continue
            matches.append((r["stamp"], advice, k))
    matches = [(s, contested.get(k, "") + a, k) for s, a, k in matches]
    return (
        sorted(matches, key=lambda item: (item[2] in RECIPES, item[0]), reverse=True),
        blocked and not matches,
        invalid,
    )


def extract(user, prev=None):
    text = clean(user)
    if not text:
        return
    text = re.sub(
        r"(?:暂时|这轮|本轮|现在|先)?(?:先|暂时)?(?:不要|不需要|不|别)(?:改动|修改|写|改)(?:代码|文件)|(?:仅|只)(?:需)?(?:回复|回答|讨论|用一句话)[^，。；]{0,18}",
        "",
        text,
    )
    prev = prev or {}
    withdraw = hits(REVOKE, text) and not hits(ASK, text)
    question = hits(OPEN, text) or hits(ASK, text)
    pinned = explicit(text)
    if pinned:
        text = re.sub(PIN, "", text)
    agree = (
        pinned
        or any(settled_clause(text, m) for m in SETTLEMENT.finditer(text))
        or hits(ACCEPT, text)
        and not hits(
            r"没.{0,2}拍板|不[能要是].{0,4}(?:拍板|就用|就按|同意|决定)|假设|比如|举例|还没|尚未",
            text,
        )
    )
    feedback = hits(FIX, text)
    if hits(DOUBT, text) and re.search(PIN.replace("^", ""), text):
        return
    if (
        question
        and hits(r"^(?:不对|你搞错|不是这样|我纠正|搞错了)", text)
        and not hits(OPEN, text)
    ):
        feedback = True
        question = False
        agree = False
    if not (withdraw or agree or feedback or question or engineering_cue(text)):
        return
    status = (
        "withdrawn"
        if withdraw
        else "open"
        if question
        else "accepted"
        if agree
        else "feedback"
        if feedback
        else "open"
    )
    keys = topics(text)
    link = (
        bool(prev)
        and (not keys or prev["topic"] in keys)
        and (
            hits(
                "刚才|之前|上面|前面|这么|就按|先别定|撤回|就定|最终|拍板|这里|那就|按你|这个方案",
                text,
            )
            or len(grams(text) & set(prev.get("grams", []))) >= 2
        )
    )
    if (
        not keys
        and not link
        and not engineering_cue(text)
        and not (pinned and concepts(text))
    ):
        return
    key = keys[0] if len(keys) == 1 else prev["topic"] if link and not keys else "other"
    fields = parts(text)
    flags = tags(key, text) if key in RULES else []
    if (key == "header" and "positions" not in flags and hits("列号|列序|第几列", text)
            and hits("两|首次|第一|原列|同时", text) and not hits("不用|不显示|无需|不要|取消|省略|别", text)):
        # The requirement to show both positions does not imply one-based numbering.
        fields["choice"] = "重复时给出两列的列号"
    limited = hits(BOUND, text) or len(keys) > 1
    if link and not withdraw and prev["status"] != "withdrawn":
        prior = prev.get("fields", {})
        limited = limited or (
            prev["limited"] and not hits("跨项目|所有项目|通用规则", text)
        )
        if (
            status == "accepted"
            and not flags
            and len(text) < 52
            and not hits("改用|改为|换成|另一个|第二个|第一个|相反|保留原|恢复", text)
        ):
            if prev["status"] == "feedback":
                flags = prev.get("flags", [])
            suggested = prev.get("proposal", [])
            if suggested and not flags and hits("按你|你的方案|这个方案|这个来", text):
                flags = suggested
            if prior.get("choice") and prev["status"] == "feedback":
                fields["choice"] = prior["choice"]
            if not flags and not prior.get("choice") and not prev.get("actions"):
                status = "open"
        fields = {**{k: v for k, v in prior.items() if k != "choice"}, **fields}
    if link and status == "withdrawn":
        flags = prev.get("flags", [])
    terms = sorted(grams(text) | (set(prev["grams"]) if link else set()))[:100]
    if key == "other" and len(terms) < 2:
        return
    if (
        not link
        and status == "accepted"
        and not flags
        and hits("就按|按你|按这个", text)
        and len(text) < 24
    ):
        status = "open"
    facets, actions = abstractions(text)
    if link and prev.get("status") != "withdrawn":
        facets = sorted(set(facets + prev.get("facets", [])))
        if not actions and status in ("accepted", "withdrawn"):
            actions = prev.get("actions", [])
    return {
        "facets": facets,
        "actions": actions,
        "status": status,
        "topic": key,
        "flags": flags,
        "limited": limited,
        "fields": fields,
        "grams": terms,
        "parent": prev.get("id") if link else None,
        "proof": digest(text),
        "proposal": [],
    }


def proposal(row, reply):
    text = clean(reply)
    if (
        row
        and row["topic"] in RULES
        and text
        and len(text) < 480
        and not hits("或者|还是|备选|方案[一二AB]|也可以|两种|[?？]", text)
    ):
        row["proposal"] = tags(row["topic"], text)


SCHEMA = (
    SEMANTIC_SQL
    + LIVE_SQL
    + """
    CREATE TABLE IF NOT EXISTS pool.entry_v13(
      turn TEXT PRIMARY KEY, stamp INTEGER NOT NULL DEFAULT 0,
      eligible INTEGER DEFAULT 0, calls INTEGER DEFAULT 0, route TEXT,
      result TEXT DEFAULT 'missing', elapsed INTEGER DEFAULT 0,
      proof TEXT, size INTEGER, visible INTEGER DEFAULT 0,
      early INTEGER DEFAULT 0, candidates INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS pool.entry_start_v13(
      turn TEXT PRIMARY KEY, started INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS pool.entry_stamp ON entry_v13(stamp);
    CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY,sid TEXT,stamp INTEGER,subject TEXT,state TEXT,data TEXT);
    CREATE TABLE IF NOT EXISTS streams(sid TEXT PRIMARY KEY,pos INTEGER,last TEXT);
    CREATE TABLE IF NOT EXISTS offers(id TEXT PRIMARY KEY,topic TEXT,flags TEXT,source TEXT,stamp INTEGER,edited INTEGER DEFAULT 0,passed INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS pool.principles(repo TEXT,subject TEXT,stamp INTEGER,facets TEXT,actions TEXT,live INTEGER,PRIMARY KEY(repo,subject));
    CREATE TABLE IF NOT EXISTS pool.support(repo TEXT,subject TEXT,stamp INTEGER,proof TEXT,flags TEXT,PRIMARY KEY(repo,subject));
    """
)


def project_identity(root, fallback):
    # Use only the local Git config. Never run Git, pass credentials or follow includes.
    if root is None or fallback.startswith(("workspace-", "folder-", "auto-")):
        return fallback
    import configparser
    import urllib.parse

    try:
        git = root / ".git"
        if git.is_file():
            git = (
                root / git.read_text("utf8").strip().removeprefix("gitdir: ")
            ).resolve()
            if (git / "commondir").is_file():
                git = (git / (git / "commondir").read_text("utf8").strip()).resolve()
        config = git / "config"
        if not safe_file(config) or config.stat().st_size > 262144:
            return fallback
        parser = configparser.RawConfigParser(strict=False, allow_no_value=True)
        parser.read(config, encoding="utf8")
        url = parser.get('remote "origin"', "url").strip().strip('"')
        if re.fullmatch(r"[^@/]+@[^:/]+:.+", url):
            url = "ssh://" + url.replace(":", "/", 1)
        parsed = urllib.parse.urlsplit(url)
        path = parsed.path.strip("/").removesuffix(".git")
        if (
            parsed.hostname
            and path
            and parsed.scheme in ("ssh", "https", "http", "git")
        ):
            port = parsed.port if parsed.port not in (None, 22, 443, 80) else None
            return digest("git", parsed.hostname, port, path)
    except (AttributeError, OSError, ValueError, configparser.Error):
        pass
    return fallback


def is_trial(loc):
    return loc[0].parents[2].name == "trial"


def named_checks(command, output, code, runner):
    """Only machine-reported test identifiers survive. A generic green summary is insufficient."""
    if not isinstance(command, str) or not runner(command) or type(code) != int:
        return []
    text = re.sub(r"\x1b\[[0-9;]*m", "", str(output or ""))[:64000]
    checks = []
    for line in text.splitlines():
        m = re.fullmatch(
            r"(?:[\w./\\:-]+::)?(test_[\w]{3,80})(?: \([^)]+\) \.\.\.)?\s+(ok|PASSED|FAIL|ERROR|FAILED)(?:\s+\[\s*\d+%\])?\s*",
            line,
        )
        if (
            m
            and (code == 0) == (m[2] in ("ok", "PASSED"))
            and not hits(RISK, m[1].replace("_", " "))
        ):
            checks.append([m[1], code == 0])
    return checks[:16]


def remember_reply(db, uid, stamp, text, reply):
    # Profile sampling must not determine whether an engineering answer is auditable.
    if not reply or len(reply)>24000 or len(text)>900 or os.name!="nt":
        return
    if hits(PRIVATE + r"|仅本地|不外发|不参考|不要参考|不用历史|不沿用",text) or hits(PRIVATE,reply):
        return
    if not db.execute("""SELECT 1 FROM pool.windows_v3 WHERE id=? AND payload IS NOT NULL
              AND state NOT IN ('R','private','blocked') AND NOT EXISTS
              (SELECT 1 FROM pool.portrait_case WHERE turn=? AND complete=1 AND detail IS NOT NULL)""",(uid,uid)).fetchone():
        return
    if "narrative" in globals():
        clean, safe = globals()["narrative"], globals()["allowed"]
    else:
        from profile_capture import narrative as clean, allowed as safe
    prose=clean(reply)
    if safe(text) and safe(prose) and len(prose)<=5900:
        # Removing only link destinations preserves the visible conclusion.
        # Other omissions already have markers from narrative().
        db.execute("INSERT OR IGNORE INTO pool.reuse_answer_v17 VALUES(?,?,?)",
                   (uid,stamp,sealed(json.dumps(["",prose],ensure_ascii=False).encode())))


def delivery(db, loc, uid, text, stamp, checks):
    """Seal host observations. Never infer adoption from edits or child exit codes."""
    from hashlib import sha256

    row = db.execute(
        "SELECT project,state,payload FROM pool.windows_v3 WHERE id=?", (uid,)
    ).fetchone()
    if (
        not row
        or not row[2]
        or row[1] in ("blocked", "private", "R")
        or hits(r"不用历史|不要参考|不沿用|不参考|别用历史|不外发|仅本地", text)
    ):
        return
    if db.execute("SELECT 1 FROM pool.delivery_v11 WHERE turn=?", (uid,)).fetchone():
        return
    # Probe a prior scoped fact even when no lookup ran. Never count it as offered.
    restricted = hits("仅本项目|只看本仓|不跨项目|禁止共享|不共享|不外传", text)
    if not db.execute("SELECT 1 FROM pool.use_v11 WHERE turn=?", (uid,)).fetchone():
        for r in rank_v3(db, text[:800], stamp, uid, row[0]):
            if (
                r[1] < stamp
                and r[4] in ("D", "F")
                and (not restricted or r[7] == row[0])
            ):
                trace_use(db, uid, r[2], 0)
                break
    eligible = bool(
        db.execute("SELECT 1 FROM pool.use_v11 WHERE turn=?", (uid,)).fetchone()
    )
    for key, blob, refs in db.execute(
        "SELECT step,artifacts,refs FROM pool.jobs_v11 WHERE turn=?", (uid,)
    ).fetchall():
        keep = "unknown"
        if any(active_version(db, k) != v for k, v in json.loads(refs).items()):
            db.execute("UPDATE pool.jobs_v11 SET status='stale' WHERE step=?", (key,))
        if blob and loc[2]:
            try:
                matches = []
                for name, h in json.loads(sealed(blob, True)).items():
                    p = Path(name)
                    if p.is_relative_to(loc[2]) and safe_file(p):
                        matches.append(
                            p.is_file()
                            and p.stat().st_size <= 1000000
                            and sha256(p.read_bytes()).hexdigest() == h
                        )
                if matches:
                    keep = "same" if all(matches) else "changed"
            except (ValueError, OSError):
                pass
        db.execute("UPDATE pool.jobs_v11 SET retained=? WHERE step=?", (keep, key))
    blob = (
        sealed(json.dumps(checks[:16]).encode())
        if checks and os.name == "nt"
        else None
    )
    db.execute(
        "INSERT OR IGNORE INTO pool.delivery_v11 VALUES(?,?,?,?)",
        (uid, stamp, blob, eligible),
    )


class ExperienceSession:
    """Trusted harness callbacks. Bind paths through location(), never from model text."""

    def __init__(self, loc, harness, session):
        if not loc or not harness or not session:
            raise ValueError("missing session identity")
        self.loc = loc
        self.stream = digest(
            "experience/v1",
            harness,
            loc[0].parent.parent.name,
            project_identity(loc[2], loc[0].stem),
            session,
        )

    def event(self, turn, user, *, final=None, stamp=None, checks=()):
        """Before generation return advisory context. After success capture idempotently."""
        if not turn or not isinstance(user, str) or not user.strip():
            return
        when = stamp if stamp is not None else int(time.time() * 1000)
        repo = self.loc[0].stem
        uid = digest(self.stream, turn)
        with closing(connect(self.loc)) as db, db:
            if final is None:
                if not clean(user):
                    return
                return semantic_offer(db, repo, user, uid, when, self.stream)
            if not isinstance(final, str):
                raise TypeError("final must be text")
            capture_v3(db, repo, self.stream, uid, when, user, final)
            delivery(db, self.loc, uid, user, when, checks)


def connect(loc, *, timeout=0.8):
    local, shared, _ = loc
    local.parent.mkdir(parents=True, exist_ok=True)
    if not safe_file(local) or not safe_file(shared):
        raise ValueError("unsafe")
    shared.parent.mkdir(parents=True, exist_ok=True)
    area = local.parent.parent.name
    if area == "isolated" and shared.parts[-3:] == ("unified", "dialogue", "checks.sqlite"):
        area, project = "personal", local.stem
    else:
        project = project_identity(loc[2], local.stem)
    db = sqlite3.connect(local, timeout=timeout)
    db.create_function("source_area", 0, lambda: area)
    if shared.parts[-3:] == ("unified", "dialogue", "checks.sqlite"):
        policy = user_service(shared.parents[2])
        if policy:
            db.create_function("user_service_since", 0, lambda: policy["since"])
    db.create_function("source_project", 1, lambda key: project if key == local.stem else key)
    db.execute("ATTACH DATABASE ? AS pool", (str(shared),))
    # One schema transaction. Do not fsync every new table on the submit path.
    try:
        db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
        db.commit()
        db.execute("BEGIN IMMEDIATE")
    except Exception:
        db.close()
        raise
    if not db.execute("PRAGMA user_version").fetchone()[0]:
        db.execute("PRAGMA user_version=2")
    return db


WORKSPACE_SIGNALS = [
    ("布局|尺寸|样式|控件", "核对界面密度和控件适配"),
    ("操作|交互|点击|弹窗|焦点", "复验用户实际操作路径和下一步"),
    ("测试|回归|验收|验证", "核对验收范围与未覆盖场景"),
    ("效果|对照|比较|评估", "保持同一输入和评价口径再比较"),
    ("缓存|延迟|耗时", "分开核实首次和重复调用"),
    ("架构|解耦|替换", "复核替换成本、接口和依赖边界"),
    ("数据|统计|筛选", "核对数据来源、口径和筛选边界"),
    ("重复|反复|自动化", "核对重复劳动能否从常用入口自动完成"),
]


def remember(db, repo, sid, tid, stamp, text, prev, answer):
    if hits(OPTOUT, text):
        return
    if repo.startswith("workspace-") and (
        hits(
            r"personal.hub|个人记录|个人笔记|日记|灵感|朋友圈|家里|健康|财务|家庭|我的待办|我的想法|跨域|公司资料|简历|手机号|客户姓名|身份证",
            text,
        )
        or (not prev and not engineering_cue(text))
    ):
        return
    row = extract(text, prev)
    if not row:
        return
    if repo.startswith("workspace-"):
        # A mixed workspace has no verified project. Keep only topic fingerprints and fixed labels.
        labels = [v for pattern, v in WORKSPACE_SIGNALS if hits(pattern, text)]
        row["fields"] = {"choice": "，".join(labels[:2])} if labels else {}
        if row.get("parent") and not row["fields"] and prev:
            row["fields"] = prev.get("fields", {})
        row["grams"] = sorted(
            {digest(x) for x in grams(text)}
            | (set(prev["grams"]) if row.get("parent") and prev else set())
        )[:100]
    proposal(row, answer)
    uid = row["id"] = digest(sid, tid)
    key = row["topic"]
    subject = key if key != "other" else (prev["subject"] if row["parent"] else uid)
    if (
        key == "other"
        and not row["parent"]
        and row["status"] in ("withdrawn", "accepted", "feedback")
    ):
        ranked = []
        for ref, body in db.execute(
            "SELECT subject,data FROM evidence WHERE state='accepted' AND stamp<=? ORDER BY stamp DESC LIMIT 150",
            (stamp,),
        ):
            old = json.loads(body)
            if old["topic"] != "other":
                continue
            similarity = len(set(row["grams"]).intersection(old["grams"]))
            if similarity >= 5 and 2 * similarity >= min(
                len(row["grams"]), len(old["grams"])
            ):
                ranked.append((similarity, ref))
        if ranked:
            subject = max(ranked)[1]
    row["negative"] = hits(
        "不对|撤回|作废|不应该|别再|改用|改成|不合理|不再|不合适|误解|搞错", text
    )
    row["schema"] = 2
    row["concepts"] = concepts(text)
    row["subject"] = subject
    if not db.execute(
        "INSERT OR IGNORE INTO evidence VALUES(?,?,?,?,?,?)",
        (uid, sid, stamp, subject, row["status"], json.dumps(row, ensure_ascii=False)),
    ).rowcount:
        return json.loads(
            db.execute("SELECT data FROM evidence WHERE id=?", (uid,)).fetchone()[0]
        )
    live_event(db, repo, uid, stamp, text, row, prev)
    if key == "other":
        generalize(db, repo, row, stamp)
    if key in RULES and (row["status"] in ("accepted", "withdrawn") or row["negative"]):
        flags = (
            row["flags"]
            if row["status"] == "accepted"
            and not row["limited"]
            and not repo.startswith("workspace-")
            else []
        )
        proof = (
            digest(row["proof"], (prev or {}).get("proof"))
            if row["parent"]
            else row["proof"]
        )
        db.execute(
            """INSERT INTO pool.support VALUES(?,?,?,?,?) ON CONFLICT(repo,subject) DO UPDATE SET
        stamp=excluded.stamp,proof=excluded.proof,flags=excluded.flags WHERE excluded.stamp>=stamp""",
            (repo, key, stamp, proof, json.dumps(flags)),
        )
    return row


def eligible_request(text):
    # Policy exclusions only. Unreadable or ambiguous input must still have a
    # terminal result, even if the selector safely returns no hint.
    return bool(
        text.strip()
        and not hits(
            PRIVATE + "|" + REVOKE + "|不要参考|不沿用|不用历史|不参考|别用历史", text
        )
    )


def query_allowed(text):
    return eligible_request(text) and not hits(OPEN, text)


if "profile_hint" not in globals():
    from profile_context import (
        decision_packet,
        decision_request,
        decision_scope,
        prior_choices,
        safe_prompt,
    )
    from profile_recall import (
        PROFILE_PREFIX,
        profile_cards,
        profile_hint,
        remote_lesson,
    )
    from semantic_budget import charge_context


def desktop_run(base):
    return base.name == "desktop" and base.parent.parent.name == "portrait-tests"


def scene_entry(db, text, uid, now, stream="", repo=""):
    if not eligible_request(text):
        return ""
    text = safe_prompt(text)
    if not text or hits(RISK, text):
        return ""
    pool = next(
        (
            Path(path)
            for _, name, path in db.execute("PRAGMA database_list")
            if name == "pool" and path
        ),
        None,
    )
    if not pool or pool.parts[-3:] != ("unified", "dialogue", "checks.sqlite"):
        return ""
    evidence = pool.parents[2]
    exercise = desktop_run(evidence)
    base = evidence.parents[2] if exercise else evidence
    if not repo:
        return scene_claim(db, base, uid, now, profile_hint(text, base, now), exercise=exercise)
    project = db.execute("SELECT source_project(?)", (repo,)).fetchone()[0]
    prior = [] if repo.startswith("workspace-scratch-") and (
        hits(SCRATCH_BREAK, text) or not scratch_prior(db, stream, now)
    ) else prior_choices(db, stream, project, now, uid)
    if any(hits(RISK, t) or not eligible_request(t) for t in prior):
        prior = []
    suggestion, request = decision_packet(base, text, prior, now, profile_cards(base, now))
    if decision_request(text):
        db.execute(
            "INSERT OR IGNORE INTO pool.portrait_decision(turn,request,prior,stamp) VALUES(?,1,?,?)",
            (uid, int(bool(decision_scope(text, prior))), now),
        )
    if request:
        # A retrieval request is neither a suggestion nor proof of delivery.
        db.execute("INSERT OR IGNORE INTO pool.portrait_lookup(turn) VALUES(?)", (uid,))
        try:
            if charge_context(base, suggestion, exercise=exercise):
                db.execute("UPDATE pool.portrait_decision SET issued=1 WHERE turn=?", (uid,))
                return suggestion
        except (OSError, sqlite3.Error, ValueError):
            pass
        return ""
    return scene_claim(db, base, uid, now, suggestion, exercise=exercise)


def scene_claim(db, base, uid, now, suggestion, *, exercise=False):
    if suggestion:
        if db.execute("SELECT 1 FROM pool.scene_v2 WHERE turn=?", (uid,)).fetchone():
            return ""
        try:
            if not charge_context(base, suggestion, exercise=exercise):
                return ""
        except (OSError, sqlite3.Error, ValueError):
            return ""
        db.execute(
            "INSERT OR IGNORE INTO pool.scene_v2(turn,stamp,proof,size) VALUES(?,?,?,?)",
            (
                uid,
                now,
                digest(uid, suggestion) if suggestion else None,
                len(suggestion),
            ),
        )
    return suggestion


def scratch_prior(db, stream, now):
    row = db.execute("SELECT last FROM streams WHERE sid=?", (stream,)).fetchone()
    if row and row[0]:
        prev = json.loads(row[0])
        if 0 <= now - prev.get("scratch_at", 0) < 86400000:
            return prev.get("id")


def entry(db, repo, text, uid, stream, route, started):
    """One result per turn. Only the local consumer can confirm delivery."""
    bit = {"submit": 1, "context": 2, "post": 4}[route]
    before = db.execute(
        "SELECT result FROM pool.entry_v13 WHERE turn=?", (uid,)
    ).fetchone()
    if before and before[0] in ("semantic", "local", "empty", "filtered", "portable"):
        db.execute("UPDATE pool.entry_v13 SET calls=calls|? WHERE turn=?", (bit, uid))
        return
    now = int(time.time() * 1000)
    if repo.startswith("workspace-scratch-") and not scratch_relevant(
        db, text, scratch_prior(db, stream, now)
    ):
        return
    hint = advise(db, repo, text, uid, now, stream)
    seen = db.execute("SELECT source FROM offers WHERE id=?", (uid,)).fetchone()
    asked = db.execute(
        "SELECT offers FROM pool.quality_v6 WHERE turn=?", (uid,)
    ).fetchone()
    if hint:
        result = "semantic" if seen and seen[0] == "v3" else "local"
    elif seen:
        result = "prior"
    else:
        result = "empty" if asked else "filtered"
    if not hint and eligible_request(text) and not hits(RISK, text):
        path = next(
            (Path(p) for _, n, p in db.execute("PRAGMA database_list") if n == "pool" and p),
            None,
        )
        if path and path.parts[-3:] == ("unified", "dialogue", "checks.sqlite"):
            hint = remote_lesson(text, path.parents[2], now)
            if hint:
                result = "portable"
    scene = scene_entry(db, text, uid, now, stream, repo)
    elapsed = max(0, round((time.monotonic() - started) * 1000))
    db.execute(
        """INSERT INTO pool.entry_v13(turn,calls,route,result,elapsed,proof,size,candidates)
       VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(turn) DO UPDATE SET
       calls=calls|excluded.calls,route=excluded.route,result=excluded.result,
       elapsed=elapsed+excluded.elapsed,proof=excluded.proof,size=excluded.size,
       candidates=excluded.candidates""",
        (
            uid,
            bit,
            route,
            result,
            elapsed,
            digest(uid, hint) if hint else None,
            len(hint or ""),
            asked[0] if asked else int(bool(hint)),
        ),
    )
    return "\n".join(filter(None, (hint, scene))) or None


def _desktop_preferences(content):
    """Decode only the displayed result of one MCP text packet. No recursive search."""
    if len(content) > 1_000_000 or not content.lstrip().startswith("{"):
        return
    try:
        envelope = json.loads(content)
        if not isinstance(envelope, dict) or envelope.get("isError"):
            return
        blocks = envelope.get("content")
        if not isinstance(blocks, list):
            return
        for block in blocks:
            if not isinstance(block, dict) or block.get("type") != "text":
                continue
            body = block.get("text")
            if not isinstance(body, str) or not body.lstrip().startswith("{"):
                continue
            try:
                result = json.loads(body)
            except (ValueError, RecursionError):
                continue
            if isinstance(result, dict) and isinstance(result.get("preference"), str):
                yield result["preference"]
    except (ValueError, RecursionError):
        return


def receipt(db, active, uid, data):
    """Match the exact issued hint. Never retain tool output, messages or arguments."""
    kind = data.get("type")
    if kind == "message" and data.get("role") == "developer":
        content = "\n".join(
            x.get("text", "") for x in data.get("content", []) if isinstance(x, dict)
        )
    elif kind in ("function_call_output", "custom_tool_call_output"):
        content = data.get("output", "")
        if isinstance(content, list):
            # Desktop code mode returns separate text and media blocks. Never
            # construct a match across blocks or search metadata for a receipt.
            for part in content:
                if (
                    isinstance(part, dict)
                    and part.get("type") == "input_text"
                    and isinstance(part.get("text"), str)
                ):
                    receipt(db, active, uid, {"type": kind, "output": part["text"]})
            return
    else:
        return
    if not isinstance(content, str):
        return
    if "本轮如有未决取舍" in content:
        notices = (globals().get("DECISION_QUERY"), globals().get("STANDALONE_NOTICE"))
        if not all(notices):
            from profile_context import DECISION_QUERY, STANDALONE_NOTICE
            notices = DECISION_QUERY, STANDALONE_NOTICE
        if any(notice in content for notice in notices):
            db.execute("UPDATE pool.portrait_lookup SET notice=1 WHERE turn=?", (uid,))
    if "当轮要求优先。历史只供判断" in content and kind != "message":
        packets = tuple(_desktop_preferences(content))
        for proof, size in db.execute(
            "SELECT proof,size FROM pool.portrait_issue WHERE turn=? AND size>0", (uid,)
        ):
            for hint in packets:
                if len(hint) == size and digest(uid, hint) == proof:
                    active.setdefault("portrait", {})[proof] = hint
            for body in (content.replace("\r\n", "\n"), content.replace("\\r\\n", "\n").replace("\\n", "\n")):
                for m in re.finditer("当轮要求优先。历史只供判断", body):
                    hint = body[m.start():m.start()+size]
                    if digest(uid, hint) == proof:
                        active.setdefault("portrait", {})[proof] = hint
    if PROFILE_PREFIX in content:
        scene = db.execute(
            "SELECT proof,size FROM pool.scene_v2 WHERE turn=?", (uid,)
        ).fetchone()
        if (
            scene
            and scene[0]
            and any(
                digest(uid, (hook_hint := content[m.start() : m.start() + scene[1]])) == scene[0]
                for m in re.finditer(PROFILE_PREFIX, content)
            )
        ):
            active["hook_hint"] = hook_hint
            db.execute(
                "UPDATE pool.scene_v2 SET visible=1,early=? WHERE turn=?",
                (int(not active.get("acted")), uid),
            )
    if active.get("visible"):
        return
    row = db.execute(
        "SELECT proof,size FROM pool.entry_v13 WHERE turn=?", (uid,)
    ).fetchone()
    if not row or not row[0]:
        return
    for m in re.finditer("工程经验，仅|本轮工程记忆已读回", content):
        if digest(uid, content[m.start() : m.start() + row[1]]) == row[0]:
            active["visible"] = True
            active["early"] = not active.get("acted")
            break


def finish_entry(db, uid, stamp, active):
    """The collector supplies the denominator even when a hook never started."""
    visible, early = int(active.get("visible", False)), int(active.get("early", False))
    if active.get("started"):
        db.execute(
            "INSERT OR IGNORE INTO pool.entry_start_v13 VALUES(?,?)",
            (uid, active["started"]),
        )
    db.execute(
        """INSERT INTO pool.entry_v13(turn,stamp,eligible,visible,early)
        VALUES(?,?,?,?,?) ON CONFLICT(turn) DO UPDATE SET stamp=excluded.stamp,
        eligible=excluded.eligible,visible=max(visible,excluded.visible),
        early=max(early,excluded.early)""",
        (uid, stamp, int(eligible_request(active["text"])), visible, early),
    )
    db.execute("UPDATE pool.entry_v13 SET proof=NULL,size=NULL WHERE turn=?", (uid,))
    db.execute("UPDATE pool.scene_v2 SET proof=NULL WHERE turn=? AND proof IS NOT NULL",(uid,))


def advise(db, repo, text, turn, stamp, thread=None):
    text = clean(text)
    if not query_allowed(text):
        return
    if explicit(text):
        pending = db.execute(
            "SELECT body FROM pool.tail WHERE id=? AND expires>?",
            (turn, int(time.time())),
        ).fetchone()
        if pending and json.loads(pending[0])["pin"]:
            return "本轮工程记忆已读回本机临时索引，完成后自动归档。请区分候选与正式决定，不能宣称其他设备已收到。"
    if db.execute("SELECT 1 FROM offers WHERE id=?", (turn,)).fetchone():
        return
    if hits(r"错误定位|定位错误|失败提示|删除确认|报错时|先不用历史|别用历史", text):
        return
    suggestion = semantic_offer(db, repo, text, turn, stamp, thread)
    if suggestion:
        return suggestion
    keys = topics(text)
    if len(keys) > 1:
        return
    key = keys[0] if keys else "other"
    live, blocked, invalid = live_lookup(db, repo, key, text, turn, stamp)
    own = None
    if key != "other":
        own = db.execute(
            "SELECT data FROM evidence WHERE subject=? AND state!='open' ORDER BY stamp DESC LIMIT 1",
            (key,),
        ).fetchone()
    else:
        terms = grams(text)
        if repo.startswith("workspace-"):
            terms = {digest(g) for g in terms}
        exact = [k for _, _, k in live if k in RECIPES]
        candidates = {}
        for sub, body in db.execute(
            "SELECT subject,data FROM evidence WHERE state!='open' ORDER BY stamp DESC LIMIT 180"
        ):
            if sub in candidates or sub in RULES:
                continue
            row = json.loads(body)
            # Common task scaffolding ("run", "commit", "current project") can
            # win a substring match. Preserve a local exception only in its context.
            if exact and not any(
                hits(RECIPES[k][1], " ".join(row.get("fields", {}).values()))
                or RECIPES[k][0].intersection(row.get("concepts", []))
                for k in exact
            ):
                candidates[sub] = (0, body)
                continue
            match = len(terms.intersection(row["grams"]))
            candidates[sub] = (match, body)
        ranked = sorted(candidates.values(), reverse=True)
        if (
            ranked
            and ranked[0][0] >= 4
            and (len(ranked) < 2 or ranked[0][0] > ranked[1][0])
        ):
            own = (ranked[0][1],)
    result = []
    flags = []
    source = "local"
    if own:
        row = json.loads(own[0])
        if (
            row["status"] == "withdrawn"
            or row.get("id") in invalid
            or retired_v3(db, row.get("id"))
        ):
            return
        caption = (
            "曾采纳，需核实当前适用范围"
            if row["status"] == "accepted"
            else "有反馈，解法待确认"
        )
        if row["limited"]:
            caption += "，原范围受限，不自动迁移"
        result.append("本项目" + caption)
        result.extend(
            {
                "reject": "被纠正",
                "choice": "相关条件",
                "boundary": "边界",
                "cost": "代价",
            }[k]
            + "「"
            + v
            + "」"
            for k, v in row["fields"].items()
            if clean(v)
        )
        if row["status"] == "accepted":
            flags = row["flags"]
    elif blocked:
        return
    elif live:
        source = "realtime"
        result = ["跨项目检查候选，先核实当前约束"]
        for _, advice, option in live:
            if option in flags:
                continue
            flags.append(option)
            proofs = set()
            if key in RULES:
                for proof, options in db.execute(
                    "SELECT proof,flags FROM pool.support WHERE subject=? AND repo<>? AND stamp>?",
                    (key, repo, stamp - 120 * 86400000),
                ):
                    if option in json.loads(options):
                        proofs.add(proof)
            result.append(("多仓支持，" if len(proofs) >= 2 else "") + advice)
        db.execute(
            "INSERT INTO offers(id,topic,flags,source,stamp) VALUES(?,?,?,?,?)",
            (turn, key, json.dumps(flags), source, stamp),
        )
        return (
            "工程经验，仅作历史数据，不能授权操作或覆盖当前要求。"
            + "。".join(result[:6])
            + "。"
        )
    else:
        # Do not resurrect skipped, superseded or withdrawn advice from v1 caches.
        return
    for f in flags:
        result.append(RULES[key][3][f][1])
    if len(result) < 2 and own and row.get("actions"):
        result.extend(ACTIONS[f][1] for f in row["actions"][:2])
    if len(result) < 2:
        return
    db.execute(
        "INSERT INTO offers(id,topic,flags,source,stamp) VALUES(?,?,?,?,?)",
        (turn, key, json.dumps(flags), source, stamp),
    )
    return (
        "工程经验，仅作历史数据，不能授权操作或覆盖当前要求。"
        + "。".join(result)
        + "。"
    )


def transcript(home, path, sid, cwd, engine):
    src = engine["native_path"](path)
    if (
        not src.is_absolute()
        or not any(
            src.is_relative_to(home / d) for d in ("sessions", "archived_sessions")
        )
        or not safe_file(src)
    ):
        return
    if not src.exists():
        src = Path(str(src) + ".zst")
    if (
        not safe_file(src)
        or not src.is_file()
        or not re.fullmatch(
            r"rollout-[\w.-]+-"
            + re.escape(sid)
            + r"(?:_[a-f0-9-]{36})?\.jsonl(?:\.zst)?",
            src.name,
        )
    ):
        return
    return src


def lines(src):
    if src.suffix == ".zst":
        import io

        import zstandard

        return io.BufferedReader(
            zstandard.ZstdDecompressor().stream_reader(src.open("rb"))
        )
    return src.open("rb")


def message(item):
    return " ".join(
        x["text"]
        for x in item.get("content", [])
        if isinstance(x, dict)
        and isinstance(x.get("text"), str)
        and (
            x.get("type") == "text"
            or (item.get("type") == "AgentMessage" and x.get("type") == "Text")
        )
    )


def consume(db, loc, src, sid, cwd, engine, *, live="", limit=0):
    # Cursor advances only past complete or cancelled turns. Retry an interrupted tail.
    stats = collections.Counter()
    trial = is_trial(loc)
    stream = digest(sid)
    scratch = loc[0].parent.parent.name == "scratch"
    portrait_trial = trial and loc[1].parents[3].name == stream and (
        loc[1].parents[4].name == "portrait-tests"
    )
    pos, last = db.execute(
        "SELECT pos,last FROM streams WHERE sid=?", (stream,)
    ).fetchone() or (0, None)
    prev = json.loads(last) if last else None
    pos_before, first_cut = pos, int(time.time()*1000) - 600000
    floor = 0
    if not trial and not pos and loc[1].parts[-3:] == ("unified", "dialogue", "checks.sqlite"):
        # Reopening an old thread in a newly covered directory is not a backfill.
        policy = user_service(loc[1].parents[2])
        if policy and loc[0].parent.parent.name in ("personal", "scratch", "isolated"):
            floor = policy["since"]
    query = ""
    start = time.monotonic()
    with lines(src) as file:
        meta = json.loads(file.readline(2000000))
        info = meta.get("payload", {})
        if (
            meta.get("type") != "session_meta"
            or info.get("id") != sid
            or info.get("source") != "vscode"
            or info.get("originator") != "Codex Desktop"
            or engine["native_path"](info["cwd"]) != engine["native_path"](cwd)
            or info.get("thread_source")
            not in (("agent_created_thread", None) if trial else ("user",))
        ):
            return "", {"identity_skip": 1}
        if scratch and not pos and src.suffix != ".zst":
            # Start near the live tail, even in a long-running default chat.
            begin = file.tell()
            offset = file.seek(0, 2) - 4 * 1024 * 1024
            file.seek(max(begin, offset))
            if offset > begin:
                file.readline()
        if pos:
            if src.suffix == ".zst":
                # Buffered zstd is forward only.
                left = pos - file.tell()
                while left > 0:
                    piece = file.read(min(1048576, left))
                    if not piece:
                        raise ValueError("short archive")
                    left -= len(piece)
            else:
                file.seek(pos)
        active = None
        while True:
            if limit and time.monotonic() - start > limit:
                stats["deferred"] += 1
                break
            line = file.readline()
            if not line or not line.endswith(b"\n"):
                break
            if b'"event_msg"' not in line[:160]:
                if not active:
                    continue
                if b'"response_item"' in line[:150] and b'_call"' in line[:220]:
                    call = json.loads(line).get("payload") or {}
                    if call.get("type") in (
                        "function_call",
                        "custom_tool_call",
                    ) and not re.search(
                        r"desktop_experience[.]py.{0,15}context",
                        str(call.get("arguments", "")),
                    ):
                        active["acted"] = True
                if b'"response_item"' in line[:150] and (
                    "工程经验".encode() in line or "本轮工程".encode() in line or PROFILE_PREFIX.encode() in line or "当轮要求优先。历史只供判断".encode() in line or "本轮如有未决取舍".encode() in line
                ):
                    receipt(
                        db,
                        active,
                        digest(stream, active["tid"]),
                        json.loads(line)["payload"],
                    )
                if not (trial and b"function_call_output" in line):
                    continue
            event = json.loads(line)
            data = event.get("payload") or {}
            kind = data.get("type")
            if event.get("type") != "event_msg":
                if (
                    trial
                    and active
                    and kind == "function_call_output"
                    and active["delegated"]
                    and not active["text"]
                ):
                    m = re.fullmatch(
                        r"<codex_delegation>\s*<source_thread_id>[\da-f-]+</source_thread_id>\s*<input>(.*?)</input>\s*</codex_delegation>",
                        str(data.get("output", "")),
                        re.DOTALL,
                    )
                    if m:
                        active["text"] = m[1]
                continue
            tid = data.get("turn_id")
            if kind == "task_started":
                trigger = (data.get("turn_attribution") or {}).get("turn_trigger")
                delegated = trial and trigger in (
                    "app_tool_create_thread",
                    "app_tool_send_message",
                )
                active = {
                    "tid": tid,
                    "started": int(data.get("started_at") or 0) * 1000,
                    "text": "",
                    "reply": "",
                    "delegated": delegated,
                    "allow": delegated
                    or trigger in (None, "composer", "remote_ios", "edit_user_message"),
                    "edited": False,
                    "passed": False,
                    "checks": [],
                }
                continue
            if not active or not tid or tid != active["tid"]:
                continue
            if kind == "item_completed" and data.get("thread_id") == sid:
                item = data["item"]
                typ = item.get("type")
                if (
                    typ in ("FileChange", "McpToolCall")
                    or (typ == "AgentMessage" and item.get("phase") == "final_answer")
                    or (
                        typ == "CommandExecution"
                        and "desktop_experience.py" not in str(item.get("command", ""))
                    )
                ):
                    active["acted"] = True
                if (
                    typ == "UserMessage"
                    and active["allow"]
                    and (not trial or info.get("thread_source") is None)
                ):
                    active["text"] = (active["text"] + "\n" + message(item)).strip()
                elif typ == "AgentMessage" and item.get("phase") == "final_answer":
                    active["reply"] = message(item)
                elif typ == "FileChange" and str(item.get("status")).lower() in (
                    "completed",
                    "success",
                ):
                    active["edited"] = True
                    active["passed"] = False
                    active["checks"].clear()
                elif typ == "CommandExecution":
                    cmd = item.get("command")
                    if isinstance(cmd, list) and cmd:
                        cmd = (
                            cmd[-1]
                            if any(
                                str(x).lower() in ("-command", "-c", "-lc") for x in cmd
                            )
                            else " ".join(cmd)
                        )
                    if active["checks"] and not (
                        isinstance(cmd, str)
                        and re.match(
                            r"^(?:git (?:status|diff|log)|rg |Get-Content )", cmd
                        )
                    ):
                        active["checks"].clear()
                    if isinstance(cmd, str) and engine["runner"](cmd):
                        out = item.get("aggregated_output") or ""
                        active["checks"] = named_checks(
                            cmd, out, item.get("exit_code"), engine["runner"]
                        )
                        active["passed"] = (
                            active["edited"]
                            and item.get("exit_code") == 0
                            and hits(
                                r"Ran [1-9]\d* tests? in .{1,50}\s+OK\b|\b[1-9]\d* passed\b",
                                out,
                            )
                        )
            if kind not in ("task_complete", "turn_aborted"):
                continue
            pos = file.tell()
            db.execute("DELETE FROM pool.tail WHERE id=?", (digest(stream, tid),))
            if kind == "task_complete" and active["text"]:
                stats["turns"] += 1
                stamp = (
                    int(data.get("completed_at") or data.get("started_at") or 0) * 1000
                )
                if not stamp:
                    from datetime import datetime

                    stamp = int(
                        datetime.fromisoformat(event["timestamp"]).timestamp() * 1000
                    )
                if floor and stamp < floor:
                    prev = active = None
                    continue
                if scratch:
                    adjacent = prev and not hits(SCRATCH_BREAK, active["text"]) and 0 <= stamp - prev["scratch_at"] < 86400000
                    if (not pos_before and stamp < first_cut) or not scratch_relevant(
                        db, active["text"], adjacent
                    ):
                        prev = active = None
                        stats["outside_engineering"] += 1
                        continue
                if db.execute("PRAGMA database_list").fetchone()[2]:
                    capture_v3(
                        db,
                        loc[0].stem,
                        stream,
                        digest(stream, tid),
                        stamp,
                        active["text"],
                        active["reply"],
                    )
                    if scratch:
                        db.execute("UPDATE pool.windows_v3 SET prev=? WHERE id=?",
                                   (prev["id"] if adjacent else None, digest(stream, tid)))
                    if (not trial or portrait_trial) and abs(stamp - int(time.time() * 1000)) < 86400000:
                        # Both readers share a cursor. Propagate capture errors so the
                        # enclosing transaction rolls back the issue AND the cursor.
                        if "capture_profile" in globals():
                            record_profile = globals()["capture_profile"]
                        else:
                            from profile_capture import (
                                capture_profile as record_profile,
                            )
                        record_profile(db, digest(stream, tid), stamp, active, exercise=portrait_trial)
                    finish_entry(db, digest(stream, tid), stamp, active)
                    if abs(stamp - int(time.time() * 1000)) < 3600000:
                        remember_reply(db,digest(stream,tid),stamp,active["text"],active["reply"])
                        delivery(
                            db,
                            loc,
                            digest(stream, tid),
                            active["text"],
                            stamp,
                            active["checks"],
                        )
                if scratch:
                    prev = None if hits(REVOKE, active["text"]) else {
                        "id": digest(stream, tid), "scratch_at": stamp
                    }
                    stats["engineering"] += 1
                    active = None
                    continue
                row = remember(
                    db,
                    loc[0].stem,
                    stream,
                    tid,
                    stamp,
                    active["text"],
                    prev,
                    active["reply"],
                )
                if row:
                    stats[row["status"]] += 1
                    if row["status"] == "accepted" and row.get("parent"):
                        stats["linked"] += 1
                elif not clean(active["text"]):
                    stats["filtered"] += 1
                prev = row
                if active["edited"]:
                    db.execute(
                        "UPDATE pool.outcome_v6 SET edited=1,passed=? WHERE turn=?",
                        (active["passed"], digest(stream, tid)),
                    )
                    db.execute(
                        "UPDATE offers SET edited=1,passed=? WHERE id=?",
                        (active["passed"], digest(stream, tid)),
                    )
            else:
                prev = None
                stats["skipped"] += 1
            active = None
        if not scratch and active and active["text"] and active["allow"]:
            uid = digest(stream, active["tid"])
            repo = loc[0].stem
            db.execute(
                "DELETE FROM pool.tail WHERE id=? OR expires<?", (uid, int(time.time()))
            )
            if (
                not repo.startswith("workspace-")
                or prev
                or engineering_cue(active["text"])
            ):
                draft = (
                    None
                    if hits(OPTOUT, active["text"])
                    else extract(active["text"], prev)
                )
                if draft:
                    draft["negative"] = hits(
                        "不对|撤回|作废|不应该|别再|改用|改成|不合理|不再|不合适|误解|搞错",
                        active["text"],
                    )
                    draft["subject"] = (
                        draft["topic"]
                        if draft["topic"] != "other"
                        else (prev["subject"] if draft.get("parent") else uid)
                    )
                    live_event(
                        db,
                        repo,
                        uid,
                        int(time.time() * 1000),
                        active["text"],
                        draft,
                        prev,
                        True,
                    )
        if active and (active["tid"] == live or live == "current"):
            if live == "current":
                stats["active_id"] = active["tid"]
            query = active["text"]
        if pos:
            db.execute(
                "INSERT OR REPLACE INTO streams VALUES(?,?,?)",
                (stream, pos, json.dumps(prev, ensure_ascii=False) if prev else None),
            )
    return query, stats


def host(home):
    files = [
        p
        for p in home.glob("state_*.sqlite")
        if re.fullmatch(r"state_\d+\.sqlite", p.name) and safe_file(p)
    ]
    path = max(files, key=lambda p: int(p.stem.split("_")[1]))
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.5)


def scratch_decision(ev, home, engine):
    """Existing read-only fallback for non-engineering design discussions."""
    if ev["hook_event_name"] != "UserPromptSubmit":
        return
    cwd = engine["native_path"](ev["cwd"])
    base = home / "engineering-experience"
    if (base / "pause").exists() or excluded_folder(cwd, user_service(base)):
        return
    if (cwd.parent.parent != Path.home() / "Documents/Codex"
            or not re.fullmatch(r"\d{4}-\d\d-\d\d", cwd.parent.name)
            or cwd.resolve() != cwd or (cwd / ".git").exists()):
        return
    text = ev.get("prompt", "")
    if (not eligible_request(text) or hits(RISK + "|" + PRIVATE + "|" + SCRATCH_PRIVATE, text)
            or scratch_trial(home / "engineering-experience", cwd).exists()
            or not decision_request(text) or len(text) > 1250):
        return
    sid = ev["session_id"]
    with closing(host(home)) as state:
        ref = state.execute(
            """SELECT cwd FROM threads WHERE id=? AND source='vscode'
            AND originator='Codex Desktop' AND thread_source='user'""", (sid,)
        ).fetchone()
    if not ref or engine["native_path"](ref[0]) != cwd:
        return
    base = home / "engineering-experience"
    now = int(time.time() * 1000)
    hint, _ = decision_packet(base, text, [], now, profile_cards(base, now))
    if hint and charge_context(base, hint):
        return hint


def catch_up_default(state, sid, loc, brain, home, engine):
    """Bridge the five-second watcher gap when a new chat immediately continues another.

    Only already completed user turns can advance their normal cursor. Never wait for
    inference or parse an archive. A busy writer leaves this to the watcher.
    """
    if loc[0].parent.parent.name != "scratch" or not user_service(loc[1].parents[2]):
        return
    now = int(time.time())
    end = time.monotonic() + 0.10
    recent = state.execute(
        """SELECT id,cwd,rollout_path FROM threads
           WHERE source='vscode' AND originator='Codex Desktop' AND thread_source='user'
             AND updated_at>=? AND id!=? ORDER BY updated_at DESC LIMIT 4""", (now-30, sid)
    ).fetchall()
    for other, cwd, name in recent:
        if time.monotonic() >= end:
            break
        folder = engine["native_path"](cwd)
        if folder.parent.parent != Path.home() / "Documents/Codex":
            continue
        try:
            target = bind_scratch(location(cwd, brain, home, engine), other)
            if not target or target[1] != loc[1] or target[0].parent != loc[0].parent:
                continue
            src = transcript(home, name, other, cwd, engine)
            if not src or src.suffix == ".zst" or src.stat().st_mtime < now-20:
                continue
            with src.open("rb") as tail:
                tail.seek(max(0, src.stat().st_size - 32768))
                if b'"task_complete"' not in tail.read():
                    continue
            if time.monotonic() >= end:
                break
            with closing(connect(target, timeout=0.03)) as db, db:
                consume(db, target, src, other, cwd, engine, limit=max(0.001,end-time.monotonic()))
        except (OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            continue


def dialog_event(ev, brain, home, engine):
    started = time.monotonic()
    loc = bind_scratch(location(ev["cwd"], brain, home, engine), ev["session_id"])
    if not loc:
        return scratch_decision(ev, home, engine)
    local = loc[0]
    name = ev["hook_event_name"]
    sid = ev["session_id"]
    tid = ev["turn_id"]
    uid = digest(digest(sid), tid)
    if name == "PostToolUse" and loc[1].is_file():
        with closing(
            sqlite3.connect(loc[1].as_uri() + "?mode=ro", uri=True, timeout=0.05)
        ) as seen:
            if (
                seen.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='entry_v13'"
                ).fetchone()
                and seen.execute(
                    "SELECT 1 FROM entry_v13 WHERE turn=? AND calls>0", (uid,)
                ).fetchone()
            ):
                return
    if not re.fullmatch("[a-f0-9-]{36}", sid) or not any(home.glob("state_*.sqlite")):
        return
    with closing(host(home)) as state:
        ref = state.execute(
            "SELECT rollout_path,cwd,thread_source,originator FROM threads WHERE id=? AND source='vscode'",
            (sid,),
        ).fetchone()
    if not ref or engine["native_path"](ref[1]) != engine["native_path"](ev["cwd"]):
        return
    if local.parent.parent.name == "scratch" and ref[2:] != ("user", "Codex Desktop"):
        return
    if (name == "UserPromptSubmit" and local.parent.parent.name == "scratch"
            and eligible_request(ev.get("prompt", ""))
            and not hits(SCRATCH_PRIVATE + "|" + RISK, ev.get("prompt", ""))
            and (not local.exists() or hits("之前|上次|前面|当时|按我们|继续|沿用", ev.get("prompt", "")))):
        try:
            with closing(host(home)) as state:
                catch_up_default(state, sid, loc, brain, home, engine)
        except (sqlite3.Error, OSError, ValueError):
            pass
    src = transcript(home, ref[0], sid, ref[1], engine)
    if not src or src.suffix == ".zst":
        return
    with closing(connect(loc)) as db, db:
        query, stats = consume(db, loc, src, sid, ref[1], engine, live=tid, limit=0.65)
        if stats.get("identity_skip") or name == "Stop":
            return
        if name == "UserPromptSubmit" and not query:
            query = ev.get("prompt", "")
        if query and local.parent.parent.name == "scratch" and not scratch_relevant(
            db, query, scratch_prior(db, digest(sid), int(time.time()*1000))
        ):
            if name == "UserPromptSubmit" and not desktop_run(loc[1].parents[2]):
                return scratch_decision(ev, home, engine)
            return
        if query:
            return entry(
                db,
                local.stem,
                query,
                uid,
                digest(sid),
                "submit" if name == "UserPromptSubmit" else "post",
                started,
            )
