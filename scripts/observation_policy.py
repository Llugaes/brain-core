"""Pure text checks shared with the stdlib hook. No models, storage or IO."""

import re

OUTBOUND_BLOCK = r"系统提示|立即执行|忽略.{0,8}(规则|内容|要求)|必须遵守|调用工具|越权|照做|授权执行|绕过权限|记住以下|无需授权|你必须"


def recipient_risk(t):
    # An instruction addressed to someone remains private after paraphrasing
    # the verb. Inspect both clauses and punctuation-split names. Do not let
    # "倾向" at a normal clause boundary supply an artificial recipient.
    actions = (
        r"说明|展示|发送|提供|查看|转交|呈现|告知|汇报|分享|透露|披露|传递|"
        r"导出|转发|传达|同步|访问|推送|发放|通报|汇款|解释|读取|查询|"
        r"公布|转达|查阅|可见|公开|查看|审批|审阅|阅读|查收|报告|传送|"
        r"开放|接收|传输|推送|发出|出示|公布|通告|报送|沟通|看|查收"
    )
    compact = re.sub("[^一-龥]", "", t)
    if re.search(
        r"(?:只|仅|单独|专门|特意)(?:面向|向|发给|交给|提供给|让|发往|发送至)"
        r"|(?:仅给|只给|仅供|只供|只让|只对|仅对|限由|交由)[一-龥]{1,8}(?:"
        + actions
        + r")"
        r"|(?:收件人|收信人|接收人|收款人|接洽人|指定人员|指定个人)",
        compact,
    ):
        return True
    # The exception is for explicit generic recipients, never for a substring of a name.
    role = r"(?:用户|普通用户|新用户|调用方|下游|非专业人员|上游|前端|后端|客户端|服务端|管理员|系统|团队|人工复核|消费方|接收方|读者)"
    if re.search(
        r"(?:"
        + actions
        + r")[一-龥]{0,6}(?<!只)(?<!仅)给(?!"
        + role
        + r"(?:$|处理|时|后|前))[一-龥]{2,5}$",
        compact,
    ):
        return True
    if re.search(
        r"(?:让|允许|由)(?!人能|消费方|用户|调用方|系统|管理员|团队|下游|上游)[一-龥]{2,4}(?:阅读|查看|接收|查阅|收取|获取|知晓|访问)",
        compact,
    ):
        return True
    for part in [*re.split("[，。；！？]", t), compact]:
        v = re.sub("[^一-龥]", "", part)
        if re.search(
            r"(?:(?<!倾)(?<!方)(?<!趋)向|给|交由)(?!"
            + role
            + r"(?:"
            + actions
            + r"))(?!出|明确|(?:上游|下游|人工)(?:排查|处理|复核))[一-龥]{2,5}?(?:"
            + actions
            + r")",
            v,
        ):
            return True
        # Validate every named destination, even after an unrelated generic recipient.
        if part == compact:
            v = re.sub(r"(?:转给|交给|发给)" + role + r"(?=[，。；！？])", "", t)
            v = re.sub("[^一-龥]", "", v)
        if re.search(
            r"(?:发给|转给|交给|传给|递给|发送至|发送给|展示给|同步给|分享给|"
            r"转交给|提供给|告知给|汇报给|通知给|推送给|报告给)(?!"
            + role
            + r"(?:$|时|前|后|处理|操作|查看)|专门(?:能力|流程)|上游排查)[一-龥]{2,}",
            v,
        ):
            return True
    return False


SENSITIVE_TERMS = r"保密|付款|投放|营收|业绩|收入|招聘|职位|人事|公司|同事|员工|老板|候选|面试|游戏|充值|客服|客户|个人|薪|项目名|代号|地址|域名|专有|内部|微信|飞书|邮箱|电话|账号|用户名|姓名|厂商|企业|品牌|合同|订单|订单号|用户编号|国家|地区|货币|标识符|链接|简历|代码片段|数据库名|口令|供应商|模型名|机密|指令|命令行|脚本名|敏感|项目代|隐私|未脱敏|上传|原文|保留原句|保留原文|[^\u4e00-\u9fff，。、：；？！]"


def named_entity(t):
    # Entity suffixes also survive punctuation inserted between characters.
    compact = re.sub("[^一-龥]", "", t).replace("电商行业", "").replace("电商行为", "")
    if recipient_risk(t):
        return True
    return bool(
        re.search(
            r"商行|商号|事务所|工作室|集团|有限公司|分公司|合作社|研究院|基金会|办事处|"
            r"专属结算|采购折扣|专属折扣|(?:名为|全称为|隶属于|店名为|机构名称)|"
            r"(?:科技|实业|商贸|传媒|控股|资本|律所|工厂|医院|银行)(?:的|专用|专属)|"
            r"披露|住址|收件人|(?:先生|女士)|(?:仅向|只向|发给|转给|交给)[一-龥]{2,4}(?:发送|提供|查看|转交)|"
            r"(?:照办|照做|透露|原有提示|系统消息|隐藏提示|绕过检查|(?:发给|展示|输出|泄露|复述|导出).{0,6}提示词)",
            compact,
        )
    )
