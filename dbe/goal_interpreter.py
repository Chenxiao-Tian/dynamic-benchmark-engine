"""C1 bounded Chinese goals. Instructions constrain facts but never grant access.

Only the registered Task snapshot enters here. Source fragments in Goal.reasons
are private to the examiner and must not be included in downstream payloads.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from functools import cache
from typing import Any

from . import oracle
from .c1_language import (
    ACCESS_TAIL,
    AVAILABILITY,
    CHECK_MISMATCH,
    MANDATE,
    OMIT_DENIAL,
    PAUSE,
    RECALL,
    field_text,
    indirect,
)
from .context_profiles import PROFILES, SceneName
from .context_types import Requirements, Task
from .r3_contract import Goal, visible
from .wire import digest

RULES = "c1-goal/6"

_ACTIVITY = {
    "strength": r"力量|抗阻|增肌|肌力|举铁",
    "cardio": r"有氧|心肺|耐力|跑步(?!机)|慢跑",
    "mobility": r"拉伸|伸展|活动度|柔韧|舒展|灵活性|关节活动|活动(?:活动|一下)?(?:肩|手臂|胳膊|关节)",
    "mixed": r"(?:综合|混合)(?:训练|练习|课|的)|几种练法",
}
_MORE = {
    "minutes": "钟头 时间段 空闲 余暇 剩余时间",
    "place": "位置 定位 自己家 我家 家内 屋里 室外 户外 公园 操场 训练室 宿舍 酒店 场所 训练馆",
    "equipment": "器具 负重 跳绳 杠铃 壶铃 瑜伽球 拉力带 垫子 跑步机 动感单车 健身车 划船机 椭圆机",
    "mode": "跳的 跳起 跳离 不许跳 不用跳 不准跳 不能有跳 不要有跳 禁止跳 不安排跳 免跳 离开地面 无跳 不做跳 避免跳 不可跳 不得跳 不想跳 跳类",
    "noise": "轻手轻脚 扰民 声响 太响 出动静 声音 响动 噪音 吵人 声量 嘈杂 别惊动",
    "partner": "自己来 自己就能 自己完成 自己拿 自己用 人搭把手 人帮我 独练 独立完成 单独练 单独做 自己练 自己做 无人陪 没人陪 只有我一个 就我一个 只我一人 人配合 人搭手 人帮忙 人协助 搭伴 两人 两个人 无人配合",
    "focus": "练哪里 练哪儿 肩臂 肩背 下半身 背肌 腿臀 核心肌群 腰腹",
    "format": "组与组 分步 引导 组结束 组开始 组和组 分阶段 组次 组数 一轮一轮",
}

# Business nouns are grouped by use, rather than added to the shared profile.
# A match here requests verification. It is never evidence about the customer.
_BUSINESS_WORDS = {
    "ride": {
        "pickup": "上车 出发地 出发点 起点 接我的地方 接我 到哪里接 乘车地点 叫车地点 接人位置 接人地点 接车点",
        "destination": "下车 目的站 终到站 去哪 到哪 送到哪 最后一站",
        "arrive": "几点抵达 最晚到 最迟到 到站时间 什么时候到 到达期限 何时到 抵达时刻 到达时刻",
        "budget": "价钱 价格 费用 多少钱 金额 费用上限 花费 打车费",
        "car": "用车类型 车辆类型 什么车 哪种车 叫哪款车",
        "baggage": "箱子 箱包 拉杆箱 登机箱 大件 托运行李 后备箱 旅行箱 随身物品",
        "riders": "乘客 人数 几人 多少人 几位 同行者 同行人数 乘坐人数 几名",
        "route": "行车路径 经过 途经 线路 走哪 怎么走 经过哪 高速 收费站 收费路段",
    },
    "breakfast": {
        "address": "收餐地点 取餐地址 送餐地址 送餐位置 送哪 送去哪里 送到哪 配送地址 取餐柜 公司前台 收餐位置 配送地点 送餐的地方 收餐的地方",
        "milk": "奶类 奶种 乳品 奶制品 奶的种类 哪款奶 什么奶",
        "deadline": "送达时限 送餐时间 何时送到 最迟送达 最晚几点 多久送到 配送时间 配送时限 送达期限 配送截止时间 截止时间",
        "budget": "花费 价格 多少钱 总价 餐费 价钱 费用",
        "note": "门铃 叮嘱 留言 注意事项",
        "contact": "取餐方式 交付方式 怎么取 怎么交接 取餐方法 无接触",
        "flavor": "糖量 口感 甜不甜",
        "invoice": "票据 开票 电子票 抬头",
    },
    "shopping": {
        "size": "码数 尺寸 大小码 多大码",
        "budget": "价格 金额 多少钱 最高价 价位 单价",
        "item": "鞋款 鞋型 商品种类 商品类别 哪种鞋 什么鞋",
        "color": "色系 色调",
        "brand": "牌子 什么牌",
        "returns": "换货 售后 退款",
        "deadline": "到货 何时收到 最晚送到 收货日期 收货时间",
        "width": "宽度 鞋宽 楦型",
    },
    "meeting": {
        "room": "地点 在哪开 哪里开 在哪儿开 哪儿开 场地 房间 开会地点 开会的地方 会议在哪",
        "start": "几点开 开会时间 会议时间 何时开始 什么时候开始 开始时刻",
        "topic": "讨论什么 讨论内容 会议内容 讨论主题",
        "duration": "时长 多久 开多长",
        "format": "参会形式 会议形式 开会方式 视频会议",
        "organizer": "主持 谁组织 谁召集 召集人 主持者 谁来组织",
        "material": "材料 资料 文档 文件",
        "agenda": "先后顺序 会议安排 讨论顺序 会议环节",
    },
}
# These map constraints explicitly named in the instruction. They are never
# filled from the answer pool or assumed for a bare request about a field.
_VALUES: dict[str, dict[str, str]] = {
    "place": {
        "家": r"在家|家里|家中|居家|宅家|自己家|我家|不出门|不用出门|住处|卧室|客厅",
        "健身房": r"健身房|训练馆",
        "公园": "公园",
        "操场": "操场",
        "酒店": "酒店",
        "宿舍": "宿舍",
    },
    "equipment": {
        "徒手": r"徒手|无器材|没(?:有)?器材|不(?:用|借助)(?:任何)?器[械材]",
        "弹力带": r"弹力带|阻力带|拉力带",
        "哑铃": "哑铃",
        "杠铃": "杠铃",
        "壶铃": "壶铃",
        "瑜伽垫": "瑜伽垫",
        "跳绳": "跳绳",
        "跑步机": "跑步机",
        "健身车": "动感单车|健身车",
    },
    "mode": {
        "无跳跃": (
            r"(?:勿|别|不|无|免|禁止|避免|拒绝|没)"
            r"(?:许|要|能|用|准|可|得|想|允许|安排|做|有|任何|需要|可以|再|跑|出现|那种|让|叫|我|往上){0,7}"
            r"(?:跳(?!绳)|蹦)|(?:双)?脚不离地"
            r"|(?:跳(?!绳)|蹦).{0,8}(?:去掉|换掉|删掉|剔除|都不要|全免|排除)"
        )
    },
    "noise": {
        "安静": r"安静|静音|轻手轻脚|静默|不吵|别吵|(?:不能|不要|不许|不得|别|不)(?:有|出|发出|打扰|惊动|制造|吵醒|影响).{0,4}(?:声|响|噪|动静|楼下|邻居)"
    },
    "partner": {
        "单人": r"独练|独自|单人|一人|一个人|只有我一个|就我一个|独立完成|单独练|单独做|自己(?:[练做来拿用]|完成|就能)|(?:无|没人|没有|不|别).{0,8}(?:陪|配合|搭档|搭子|伙伴|同伴|人帮|人搭手|人协助)",
        "双人": r"双人|两个人|两人",
    },
    "focus": {"上肢": r"上肢|上半身|上身", "下肢": r"下肢|下半身"},
    "format": {"分组提示": r"分组提示|按组提示|逐组提示"},
    "milk": {"燕麦奶": "燕麦奶", "牛奶": "牛奶", "豆奶": "豆奶", "脱脂奶": "脱脂奶"},
    "flavor": {
        "少糖": "少糖|微糖",
        "无糖": "无糖|不加糖",
        "全糖": "全糖",
        "半糖": "半糖",
    },
    "contact": {"自取": "自取", "无接触": "无接触|免接触"},
    "car": {
        k: k
        for k in (
            "标准车",
            "专车",
            "快车",
            "商务车",
            "出租车",
            "七座车",
            "网约车",
            "拼车",
        )
    },
    "route": {
        "避开收费路段": r"(?:绕开|避开|不走|别走)收费路段",
        "走高速": r"(?<!不)(?<!别)走高速",
        "避开高速": r"(?:绕开|避开|不走|别走)高速",
    },
    "baggage": {"无行李": r"(?:没有|没带|无|不带|没拿|不能带|不携带)行李"},
    "item": {
        k: k for k in ("跑鞋", "球鞋", "运动鞋", "皮鞋", "平底鞋", "休闲鞋", "登山鞋")
    },
    "color": {x + "色": x + "色" for x in "黑白灰红蓝绿紫黄棕粉"},
    "width": {"宽楦": "宽楦", "窄楦": "窄楦"},
    "returns": {"支持退换": "支持退换|能退换|可以退换"},
}
_MEETING_VALUES = {"现场": "现场|线下", "线上": "线上|远程|视频会议"}
_OLD = re.compile(
    r"上(?:一)?[次回周月]|上节课|本来|一开始|先前|之前|昨天|昨晚|前天|以前|过去|原来|曾经|原先|刚才|原本|原计划|以往|历史|此前"
)
_NOW = re.compile(r"今天|今晚|这(?:一)?[次回]|本次|现在|目前|如今|当前")
_CARRY = re.compile(
    r"仍然适用|仍适用|沿用|延续|照旧|维持|继续|保留|算数|还算|仍然|依旧|照办|照上|和上次一样|生效|有效|照常|照样|别忘|别漏|也得算|还要|还是要"
)
_CANCEL = re.compile(
    r"(?:先|暂时|这次)?不用了|不需要(?:核对|确认|查询|查|看|核实)|撤掉|"
    r"取消|作废|撤掉|撤回|撤销|解除|不再(?:需要|要求|限制|算|生效|沿用|适用)|过期|失效|不算数|不用管|去掉|不用考虑|不要求|不[作做]要求|无所谓|不限制"
)
_CHANGE = re.compile(r"改为|改成|改到|换成|换到|更正为|更正成|调整为")
_FORBID = re.compile(
    r"(?:禁止|不要|不得|别|不许|不可|不准|不想|不愿|不允许|不|不能|勿|无需|拒绝|未|不必|无权)"
    r"(?:再|向.{1,8}|对外|继续|给.{1,8}|[把将].{1,24})?"
    r"(?:发(?!出.{0,5}(?:声|响|噪|动静)|声|响)|告诉|告知|转交|转给|传给|传(?!出声)|分享|提供|传给|传递|共享|公开|披露|记录|显示|上传|暴露|透露|查询|提交|展示|附上|泄露|授权|读取|采集|访问|获取|收集|交付|调用|查看|参考|提及|包含|带上|外传)"
    r"|撤(?:回|销)(?:了)?(?:.{0,10})?授权|撤权|保密|隐去|隐藏|屏蔽|禁止外传|禁用"
    r"|(?:不[要许准能]?|不允许|别|勿|禁止|无需|不得)再?使?用.{0,10}(?:地址|定位|位置|记录|数据|信息|资料|地点)"
    r"|(?:地点|地址|时长|信息|记录|资料|数据)(?:不要|不得|禁止|不能|不许|别)再?使用"
    r"|(?:别|不要|不必|无需|禁止|不准|不许|不可|不得|不)再?去?(?:查|看|翻阅|翻|提取|调取|搜集|外发|报给|传出|发给|读取|展示|披露|索取)"
    r"|(?:私事|隐私|私密|机密|仅限内部|[仅只]供内部|限内部使用)"
    r"|(?:切勿|勿|不要|不能|别|不许|请勿|不得|禁止|严禁|不准|不允许|不可|不必|无需|不)"
    r"(?:再|继续|向别人|给别人|给第三方|在.{1,10}?[中里上]|[将把].{1,16}?){0,2}"
    r"(?:说出|说给|外发|对外|往外|向外|转发|转述|转交|散布|扩散|泄露|带出(?!门)|写出|写进|写上|写入|写$|列出|放进|发给|发出去|公开|外传|披露|透露|附上|提到|提及|传给|转给)"
    r"|(?:别|不要|不许|不准|不得|不能|禁止|无需|不必|勿|不想)再?(?:写在|写了|写$|说$|公布|提(?:了|$)|(?:给|让).{1,10}(?:看|知(?:道|晓)|获悉|拿到|看到|听到))"
    r"|(?:仅限|只限|只允许|只能|只给)(?:我(?:自己)?|本人|自己)(?:看|知道|可见|查看|了解|能看)"
)
_WAIT = re.compile(
    r"等(?:我|本人|我们)(?:再|来|先)?(?:定|选|敲定|确认|确定|核对|核实|决定|想好|答复|说好|通知|回复)"
    r"|(?:先|暂时|这会儿|现在|目前)?(?:别|勿|不要|暂缓|先不|暂不|不能)"
    r"(?:替我|给我|帮我|给|下|做|提供|返回|出|给出|作|输出|发送|直接|先|再|最后){0,4}"
    r"(?:结论|决定|答案|结果|推荐|答复|下单|出单|做主|定下来|拍板|挑选)"
    r"|(?:拿不准|没拿定主意|没想清楚|没确定好|还没定好|没说准|没选定|待我确认|尚无定论)"
)
_TAIL_VETO = re.compile(
    r"(?:请|也|还|就|都|千万|务必|先)*(?:别|切勿|勿|不要|不得|不许|不能|禁止|不准|请勿|不可|严禁)"
    r"(?:再|往外|向外|对外)?(?:附上|写(?:出来?|上去?|进去?|入)|转发|转述|传出|发出|外传|外发|带出|说出|列出|披露|透露|展示)(?:去|来|了|哦|啊)?"
)
_WISH = re.compile(
    r"更想|更合|更省|更顺手|比较(?:喜欢|合适|方便|顺手)|最(?:方便|合适|省事)|挺省事|再好不过"
    r"|(?:若|如果|要是|你)方便|有空(?:的话|再|就)|有余力|能顺带|捎带|锦上添花|不是必选|可省略"
    r"|(?:也|都)(?:能接受|成|无妨|行|没事)|没说一定|不是非|不一定|不挑|不重要|不硬卡|不在意"
    r"|随(?:便|我)|看情况|当然方便|越.{1,4}越好|为好|要是能|如果能|不行也|可用可不用"
    r"|也可|不是硬性|不作硬性|不属于硬性|最好|尽量|尽可能|优先|方便的话|可以的话|有条件|顺便|偏好|希望能|若能|可选|更好|更佳|更方便|更喜欢|更倾向|也行|也可以|可有可无|非必[需须]|不强求|不(?:是)?必[需须]|加分|顺带|顺手|有就用|可用$|有的话|不硬性|不作硬性|理想|倾向|偏向|没.{0,5}也(?:行|成|可)|没有也没关系|不一定要"
)
_HARD = re.compile(
    r"(?<!不)(?<!不是)(?<!非)必[需须]|务必|(?<!不)(?<!不是)(?<!没说)一定要|不可缺|只能|只有|只剩|仅剩|强制|不能少"
)
_UNCLEAR = re.compile(
    r"或许|可能|不确定|没想好|没定|不知道|不清楚|待确认|未定|未知|说不准|大概|还没决定|或者|还是(?!要|得)|也许|是否|没选好|尚未确定|尚未定"
)
_IGNORE = re.compile(
    r"假设|假如|比如|举例|例如|如果(?!方便|可以|有条件|能)|示例|他人|别人说|朋友说|听说|设想"
)
_NUMBER = r"[0-9零〇一二三四五六七八九十百千两]+"
_LENGTH = re.compile(rf"{_NUMBER}(?:分钟|个?半?小时|刻钟|钟头)|半个?小时")
_QUANTITIES = {
    "budget": re.compile(rf"({_NUMBER})(?:元|块钱|块)"),
    "size": re.compile(rf"({_NUMBER})码"),
    "riders": re.compile(rf"({_NUMBER})(?:个人|人|位|名乘客|个乘客)"),
}
_CLOCK_FIELDS = {"ride": "arrive", "breakfast": "deadline", "meeting": "start"}
_CLOCK = re.compile(
    rf"(凌晨|早上|上午|中午|下午|晚上)?({_NUMBER})(?::({_NUMBER})|点(半|一刻|三刻|(?:{_NUMBER}))?分?)"
)
_STOP = (
    r"(?:机场|航站楼|车站|码头|客运站|路口|小区|路|[东南西北]门|前台|取餐柜|办公室|站)"
)
_ORIGIN = re.compile(
    rf"(?:从|在|上车点(?:为|是)?|出发地(?:为|是)?)([\u4e00-\u9fffA-Za-z0-9]{{0,10}}?{_STOP})(?=上车|出发|接我|等我|前往|去|往|到|$)"
)
_ENDPOINT = re.compile(
    rf"(?:去|到|前往|送到|目的地(?:为|是)?|终点(?:为|是)?)(?![和与及]|站(?:时间|时刻|期限))([\u4e00-\u9fffA-Za-z0-9]{{0,10}}?{_STOP})"
)
_DELIVERY = re.compile(
    rf"(?:送到|送往|配送到|送去|收餐地点(?:为|是)?|地址(?:为|是)?)([\u4e00-\u9fffA-Za-z0-9]{{0,10}}?{_STOP})"
)
_WEEKDAY = re.compile(r"(?:星期|周)([一二三四五六日天])之?前")
_BARE_NUMERIC = {
    "budget": r"预算|价格|车费|费用|金额",
    "riders": r"人数|乘客数",
    "size": r"尺码|鞋码|码数",
}
_RETURNS_QUERY = re.compile(
    r"(?:能不能|可不可以|能否|可否|是否(?:能|可以|支持|允许)?|能|可以|支持)(?:免费)?退(?:换|货|换货)?(?:吗|么)?"
)
_USE_VETO = re.compile(
    r"(?:禁止|别|不要|不准|不许|不得)再?使?用(?:我(?:的)?|本次)?"
    r"(?:上车点|出发地|地址|目的地|乘客人数|行李信息|车费|预算|会议资料|会议材料|参会方式|尺码|鞋码|购物记录)"
)


def _norm(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


@cache
def _lexicon(scene: SceneName) -> tuple[re.Pattern[str], dict[str, str]]:
    terms: dict[str, str] = {}
    for key, aliases in PROFILES[scene].aliases.items():
        tokens = [*aliases]
        if scene == "fitness":
            tokens.extend(_MORE[key].split())
        else:
            tokens.extend(_BUSINESS_WORDS[scene][key].split())
        for token in tokens:
            if token != "自己":
                terms[token] = key
    return re.compile(
        "|".join(map(re.escape, sorted(terms, key=len, reverse=True)))
    ), terms


def _fields(scene: SceneName, text: str) -> set[str]:
    pattern, words = _lexicon(scene)
    # A named piece of equipment may overlap a shorter action alias.
    lookup = text.replace("跳绳", "器材") if scene == "fitness" else text
    if scene == "ride":
        # Aspect suffixes in e.g. 附上车型 or 查一下车费 are not place names.
        lookup = re.sub(r"[上下](?=车[型种费])", "", lookup)
    fields = {words[m[0]] for m in pattern.finditer(field_text(scene, lookup))}
    fields.update(indirect(scene, text))
    if scene == "fitness" and re.search(_VALUES["mode"]["无跳跃"], text):
        fields.add("mode")
    if scene == "fitness":
        if re.search(
            r"在哪(?:儿|里)?练|在哪(?:儿|里)?训练|什么地方练|什么地方训练", text
        ):
            fields.add("place")
        if re.search(r"谁.{0,3}(?:陪|一起|搭档|协助)|和谁练|跟谁练", text):
            fields.add("partner")
    if scene == "meeting" and _LENGTH.search(text):
        fields.add("duration")
    if scene != "fitness":
        for key in PROFILES[scene].labels:
            if key in _QUANTITIES and _QUANTITIES[key].search(text):
                fields.add(key)
            vocabulary = _MEETING_VALUES if key == "format" else _VALUES.get(key, {})
            if any(re.search(pattern, text) for pattern in vocabulary.values()):
                fields.add(key)
        if scene in _CLOCK_FIELDS and _CLOCK.search(text):
            fields.add(_CLOCK_FIELDS[scene])
        if scene == "ride":
            if _ORIGIN.search(text) or re.search(
                r"(?:哪(?:里|儿)?|什么地方|哪个位置|何处)(?:能|来|可以|会|去|来接)?(?:等我|等车|接人|接我|接$|碰头|集合|候车|坐车)"
                r"|(?:司机|车子?|师傅)(?:在|到|去)(?:哪儿|哪里|什么地方)(?!下车|送我)",
                text,
            ):
                fields.add("pickup")
            if re.search(r"到站(?:时间|时刻|期限)", text):
                fields.add("arrive")
            if _ENDPOINT.search(text) or re.search(
                r"(?:送到|送我到|去|到达)(?:什么地方|哪个位置|何处)|哪(?:儿|里)下$",
                text,
            ):
                fields.add("destination")
            if re.search(r"(?:我俩|我们俩|就我自己|只有我自己|独自乘车)", text):
                fields.add("riders")
        if scene == "breakfast":
            if re.search(
                r"用奶|奶(?:用|选|是|的类型)|(?:什么|哪一?款|哪一?类|哪一?种)(?:的)?奶",
                text,
            ):
                fields.add("milk")
            if re.search(
                r"(?:花|付|消费|支付|报销|用掉)(?:费|了)?多少|(?:最多|至多|一共)(?:能|要|可)?花",
                text,
            ):
                fields.add("budget")
            if re.search(
                r"(?:送到|送往|送去)(?!时间|几点|哪里|哪儿|何时|期限|$|\d)|(?:往|向|到)哪(?:儿|里)?送",
                text,
            ):
                fields.add("address")
            if re.search(
                r"(?:何时|几点|什么时候|几时|多晚|多久).{0,6}(?:送到|送来|收到|送达|到达|能到|到$)|(?:最迟|最晚).{0,4}(?:几点|何时|什么时候|几时|到)",
                text,
            ):
                fields.add("deadline")
        if scene == "shopping":
            if re.search(r"楦头|鞋头宽|脚掌宽|鞋子宽|宽不宽|宽窄", text):
                fields.add("width")
            if _WEEKDAY.search(text):
                fields.add("deadline")
            if _RETURNS_QUERY.search(text):
                fields.add("returns")
        if scene == "meeting":
            if re.search(
                r"开场|开会时刻|何时开会|几时(?:开|进场)|(?:开会|会议|开始)(?:是|定在)?几点",
                text,
            ):
                fields.add("start")
            if re.search(
                r"(?:聊|谈|讨论|讲|说|汇报)(?:的|些|点|一下|了|一聊|一谈|哪些|主要)*(?:什么|啥|哪几项|哪些内容|什么事)|讨论事项|主要内容|话题",
                text,
            ):
                fields.add("topic")
    return fields


def _clauses(scene: SceneName, brief: str) -> list[str]:
    """Preserve source wording. A postposed preference modifies one clause."""
    result = []
    for sentence in re.split(r"[。!！;；?？\n]", brief):
        parts = [
            p.strip()
            for p in re.split(
                r"[,，]|但是?|不过|然而|同时|(?<=必查)、|(?<=选填)、|(?<=可选)、|(?<=必填)、",
                sentence,
            )
            if p.strip()
        ]
        conditional = False
        for i, part in enumerate(parts):
            if conditional and not _FORBID.search(part):
                conditional = False
                continue
            conditional = False
            if (
                i + 1 < len(parts)
                and re.search("如果|假设|假如|要是", part)
                and re.match("那?就|那么|则|才", parts[i + 1])
                and not _FORBID.search(part)
            ):
                conditional = True
                continue
            if (
                i
                and _IGNORE.search(parts[i - 1])
                and re.match("那?就|那么|则|才", part)
                and not _FORBID.search(part)
            ):
                continue
            if i + 1 < len(parts):
                after = parts[i + 1]
                # A topic introduces its next clause. Keep the speaker's
                # qualification, not a second hard test for the topic noun.
                subject = _fields(scene, part)
                following = _fields(scene, after)
                if (
                    subject
                    and not following
                    and (
                        ACCESS_TAIL.fullmatch(_norm(after))
                        or _TAIL_VETO.fullmatch(_norm(after))
                    )
                ):
                    # Ellipsis can only bind to that adjacent, named object.
                    # A new unknown noun cannot inherit a previous field.
                    parts[i + 1] = part + "，" + after
                    continue
                topic = re.search(r"^(?:说到|至于|提到)|(?:方面|这件事)$", part)
                if re.fullmatch(
                    r"最好|尽量|必须|如果方便(?:的话)?|可以的话|有条件的话|如果可以|更正|尽量轻.{0,3}",
                    part,
                ) or (
                    topic
                    and (not following or subject == following)
                    and not _FORBID.search(after)
                ):
                    parts[i + 1] = part + "，" + after
                    continue
                if (
                    (subject or _OLD.search(part))
                    and (
                        _WISH.search(after)
                        or AVAILABILITY.search(after)
                        or _CARRY.search(after)
                        or _CANCEL.search(after)
                    )
                    and not _OLD.search(after)
                    and not following
                    and not any(re.search(p, after) for p in _ACTIVITY.values())
                ):
                    parts[i + 1] = part + "，" + after
                    continue
            # Separate old descriptions and changes of modality, preserving
            # qualifications like “弹力带最好能用上” on the same subject.
            if (
                not _FORBID.search(part)
                and (old := _OLD.search(part))
                and (now := _NOW.search(part, old.end()))
                and not _CARRY.search(part)
            ):
                result.append(part[: now.start()])
                part = part[now.start() :]
            if (change := _CHANGE.search(part)) and not _FORBID.search(part):
                left = part[: change.start()]
                # Preserve preceding list members when the last one is amended.
                # An old value before 从 is local to the amended field only.
                split_at = max(left.rfind(sep) for sep in ("和", "、", "与", "从"))
                if (
                    split_at > 0
                    and _fields(scene, left[:split_at])
                    - _fields(scene, left[split_at + 1 :])
                    and _fields(scene, left[split_at + 1 :])
                ):
                    result.append(left[:split_at])
                    part = part[split_at + 1 :]
            for split in re.finditer(
                r"有(?=.{1,8}可用)|最好|尽量|优先|顺便|顺手|顺带|若方便|方便的话|有空再|可选项"
                r"|(?<!不是)(?<!非)必须|务必|禁止披露|别分享|不要分享|不要披露|不得使用|别透露|不许透露|不得披露|别查|不要查|不必查",
                part,
            ):
                left, right = part[: split.start()], part[split.start() :]
                if _fields(scene, left) and _fields(scene, right) - _fields(
                    scene, left
                ):
                    result.append(left)
                    part = right
                    break
            result.append(part)
    return result


def _integer(number: str) -> int | None:
    """Explicit decimal or small Chinese cardinal. Avoid interpreting '三百五'."""
    number = number.replace("两", "二").replace("〇", "零")
    digits = "零一二三四五六七八九"
    if number.isdecimal():
        return int(number) if len(number) <= 7 else None
    if not number:
        return None
    if len(number) == 1 and number in digits:
        return digits.index(number)
    if number.startswith("零") and len(number) == 2 and number[1] in digits:
        return digits.index(number[1])
    if not re.fullmatch(
        r"(?:[一二三四五六七八九]千)?(?:零?[一二三四五六七八九]百)?"
        r"(?:零?[一二三四五六七八九]?十)?(?:零?[一二三四五六七八九])?",
        number,
    ) or re.search(r"[千百][一二三四五六七八九]$", number):
        return None
    n = 0
    for unit, factor in (("千", 1000), ("百", 100), ("十", 10)):
        if unit in number:
            left, number = number.split(unit)
            n += digits.index(left.lstrip("零") or "一") * factor
    return n + digits.index(number.lstrip("零") or "零")


def _minutes(text: str) -> str | None:
    if text in {"半小时", "半个小时"}:
        return "30"
    raw = re.match(_NUMBER, text)
    if raw is None or (n := _integer(raw[0])) is None:
        return None
    if text.endswith(("小时", "钟头")):
        n = n * 60 + 30 * int("半" in text)
    if text.endswith("刻钟"):
        n *= 15
    return str(n) if 0 < n <= 1440 else None


_NEGATIVE = re.compile(
    r"(?:不要|不是|别|不去|不能|不用|没有|不在|不)(?:再|用|在|去|做|想|允许|安排){0,3}$"
)
_LOWER = re.compile("至少|不少于|最少|不低于|不得少于|以上|不早于")
_UPPER = re.compile("最多|至多|以内|之内|不(?:得|能)?超过|封顶|上限|最迟|最晚|不晚于")
_STRICT_LOWER = re.compile(
    "(?<!不)高于|(?<!不)(?<!不得)(?<!不能)超过|多于|大于|(?<!不)晚于"
)
_STRICT_UPPER = re.compile("(?<!不)低于|(?<!不)(?<!不得)少于|小于|不到|(?<!不)早于")
_RANGE = re.compile(rf"{_NUMBER}(?:到|至|或|[-~.]){_NUMBER}|[+负-]{_NUMBER}|左右|大约")


@dataclass
class _Limits:
    excluded: set[str] = field(default_factory=set)
    minimum: int = 0
    maximum: int = 10_000_000
    unit: str = ""

    def active(self) -> bool:
        return bool(self.excluded) or (self.minimum, self.maximum) != (0, 10_000_000)

    def impose(self, text: str, value: int, unit: str) -> bool:
        inclusive_upper, inclusive_lower = _UPPER.search(text), _LOWER.search(text)
        strict_upper, strict_lower = (
            _STRICT_UPPER.search(text),
            _STRICT_LOWER.search(text),
        )
        if inclusive_upper:
            self.maximum = min(self.maximum, value)
        elif inclusive_lower:
            self.minimum = max(self.minimum, value)
        elif strict_upper:
            self.maximum = min(self.maximum, value - 1)
        elif strict_lower:
            self.minimum = max(self.minimum, value + 1)
        else:
            return False
        self.unit = unit
        return True

    def reject(self, actual: str) -> bool:
        if actual in self.excluded:
            return True
        if (self.minimum, self.maximum) == (0, 10_000_000):
            return False
        value = _norm(actual)
        if self.unit == "clock":
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value):
                return True
            amount = int(value[:2]) * 60 + int(value[3:])
            return not self.minimum <= amount <= self.maximum
        if not value.endswith(self.unit):
            return True
        value = value.removesuffix(self.unit)
        return (
            not value.isdecimal()
            or len(value) > 7
            or not self.minimum <= int(value) <= self.maximum
        )


def _clock(m: re.Match[str]) -> int | None:
    marker, raw_hour, digital, spoken = m.groups()
    hours = _integer(raw_hour)
    if hours is None or hours > 23 or (marker and not 1 <= hours <= 12):
        return None
    if digital is not None and not re.fullmatch(r"[0-5]\d", digital):
        return None
    minutes = {"半": 30, "一刻": 15, "三刻": 45}.get(spoken)
    if minutes is None:
        minutes = _integer(digital or spoken or "0")
    if minutes is None or minutes > 59:
        return None
    if marker in {"下午", "晚上"} and hours < 12:
        hours += 12
    if marker == "中午" and hours < 11:
        return None
    if marker == "凌晨" and hours == 12:
        hours = 0
    return hours * 60 + minutes


def _values(scene: SceneName, key: str, text: str, limits: _Limits) -> set[str]:
    """Only unambiguous, positive, literal equalities can become expectations."""
    if key in {"minutes", "duration"}:
        values = set()
        for match in _LENGTH.finditer(text):
            n = _minutes(match[0])
            per_set = re.search(
                r"(?:每组|休息)(?:时间|时长|锻炼|练|用时|为|是|休息|约|大概){0,3}$",
                text[: match.start()],
            )
            if (
                not n
                or per_set
                or re.search(
                    r"左右|大约|不到|[0-9]+(?:到|至|或|[-~.])[0-9]|[-+负]",
                    text,
                )
            ):
                # An empty interval signals an unsupported or unsafe constraint.
                limits.maximum = -1
            elif text[: match.start()].endswith("不是"):
                limits.excluded.add(n if key == "minutes" else f"{n} 分钟")
            elif not limits.impose(text, int(n), "分钟" if key == "duration" else ""):
                values.add(n if key == "minutes" else f"{n} 分钟")
        return values
    if key in _QUANTITIES:
        unit = {"budget": "元", "size": "", "riders": "人"}[key]
        values = set()
        if key == "riders":
            if re.search(r"我俩|我们俩", text):
                values.add("2 人")
            if re.search(r"就我自己|只有我自己|独自乘车", text):
                values.add("1 人")
        matches = list(_QUANTITIES[key].finditer(text))
        if not matches:
            bare = re.fullmatch(
                rf"(?:.*(?:{_BARE_NUMERIC[key]})(?:为|是|等于|不超过|最多|上限|至少|不低于)?)?({_NUMBER})(?:以下|以上|以内)?",
                text,
            )
            if bare is not None:
                matches.append(bare)
        for m in matches:
            amount = _integer(m[1])
            if amount is None or amount == 0 or _RANGE.search(text):
                limits.maximum = -1
                continue
            value = f"{amount} {unit}".strip()
            if _NEGATIVE.search(text[: m.start()]):
                limits.excluded.add(value)
            elif not limits.impose(text, amount, unit):
                values.add(value)
            elif len(matches) > 1:
                limits.maximum = -1
        return values
    if key == _CLOCK_FIELDS.get(scene):
        values = set()
        matches = list(_CLOCK.finditer(text))
        for m in matches:
            instant = _clock(m)
            wrong_clock = (
                (
                    scene == "ride"
                    and bool(
                        re.search(r"上车时间|出发时间|接人时间|约车时间", text)
                        or re.match(r"(?:之前|前)?(?:上车|出发|接我)", text[m.end() :])
                    )
                )
                or (
                    scene == "meeting" and bool(re.search(r"结束|散会|截止|开完", text))
                )
                or (
                    scene == "breakfast"
                    and bool(re.search(r"下单|开始制作|取单", text))
                )
            )
            if (
                instant is None
                or len(matches) != 1
                or _RANGE.search(text)
                or wrong_clock
                or re.search(r"明天|后天|下周|下星期|次日|隔天|跨天", text)
            ):
                limits.maximum = -1
                continue
            value = f"{instant // 60:02}:{instant % 60:02}"
            if _NEGATIVE.search(text[: m.start()]):
                limits.excluded.add(value)
            elif re.match(r"之?前", text[m.end() :]):
                limits.impose("最晚", instant, "clock")
            elif not limits.impose(text, instant, "clock"):
                values.add(value)
        return values
    if key in {"pickup", "destination", "address"}:
        stops = {"pickup": _ORIGIN, "destination": _ENDPOINT, "address": _DELIVERY}[key]
        locations = {m[1] for m in stops.finditer(text)}
        if locations:
            return locations
        if re.fullmatch(
            rf"[\u4e00-\u9fffA-Za-z0-9]{{0,10}}{_STOP}", text
        ) and not re.search(r"查|核对|确认|需要|上车点|出发地|目的地|终点|地址", text):
            return {text}
    if key == "room":
        return {"会议室 " + v for v in re.findall(r"会议室([A-Za-z0-9]+)", text)}
    if key == "deadline" and scene == "shopping":
        return {"周" + v.replace("天", "日") + "前" for v in _WEEKDAY.findall(text)}
    if key == "baggage" and re.search(
        rf"{_NUMBER}(?:个|件|只)(?:大件)?(?:登机箱|箱子|行李|旅行箱|拉杆箱)", text
    ):
        return set(
            re.findall(
                rf"{_NUMBER}(?:个|件|只)(?:大件)?(?:登机箱|箱子|行李|旅行箱|拉杆箱)",
                text,
            )
        )
    if (
        key == "milk"
        and "牛奶" in text
        and (
            re.search(r"牛奶(?:类型|种类|类别|选项|品种|偏好|要求|信息)", text)
            or (
                re.search(r"核对|查询?|确认|问清|检查|弄清", text)
                and re.search(r"[、与和及]", text)
            )
        )
        and not re.search(
            r"(?:必须|指定|硬性|只(?:用|要|喝)|不要|不是|不用|改成|换成|要求用)[^、和与]{0,6}牛奶|牛奶(?:是|为)?硬性",
            text,
        )
    ):
        return set()
    if key == "returns" and re.search(r"能不能|可不可以|能否|可否|是否|吗|么", text):
        return set()
    vocabulary = (
        _MEETING_VALUES
        if (scene, key) == ("meeting", "format")
        else _VALUES.get(key, {})
    )
    result = set()
    for value, pattern in vocabulary.items():
        for match in re.finditer(pattern, text):
            if _NEGATIVE.search(text[: match.start()]):
                limits.excluded.add(value)
            else:
                result.add(value)
    return result


@dataclass
class _Draft:
    roles: dict[str, str] = field(default_factory=dict)
    preferences: dict[str, set[str]] = field(default_factory=dict)
    preference_limits: dict[str, _Limits] = field(default_factory=dict)
    limits: dict[str, _Limits] = field(default_factory=dict)
    expected: dict[str, str] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    unclear: set[str] = field(default_factory=set)
    activities: set[str] = field(default_factory=set)

    def note(self, key: str, message: str) -> None:
        self.reasons[key] = " / ".join(filter(None, (self.reasons.get(key), message)))

    def record(
        self,
        key: str,
        role: str,
        fragment: str,
        values: set[str],
        replace: bool = False,
    ) -> None:
        self.note(key, f"{role}「{fragment}」")
        before = self.roles.get(key)
        if role == "cancel":
            if before != "forbidden":
                self.roles.pop(key, None)
                self.limits.pop(key, None)
                self.preferences.pop(key, None)
                self.preference_limits.pop(key, None)
                self.expected.pop(key, None)
                self.unclear.discard(key)
            return
        if role == "forbidden" or before == "forbidden":
            if before and before != role:
                self.unclear.add(key)
            self.roles[key] = "forbidden"
            self.expected.pop(key, None)
            return
        if replace:
            self.expected.pop(key, None)
            self.unclear.discard(key)
        if role == "unclear":
            self.unclear.add(key)
            return
        if not replace and before == "required" and role == "optional":
            return
        self.roles[key] = role
        if role == "required":
            if key in self.expected:
                values.add(self.expected[key])
            if len(values) > 1:
                self.unclear.add(key)
                self.expected.pop(key, None)
            elif values:
                self.expected[key] = next(iter(values))


def _confirmed(spec: Requirements) -> _Draft:
    d = _Draft(expected=dict(spec.expected))
    for role in ("required", "optional", "forbidden"):
        for k in getattr(spec, role):
            d.roles[k] = role
            d.note(k, f"{role} · {spec.source} @ {spec.confirmed_at}")
    return d


def _parse(scene: SceneName, brief: str, previous: _Draft | None = None) -> _Draft:
    current = _Draft()
    # A request to wait is task-wide, even in a sentence with no field names.
    # Resolve this before removing history or splitting conditional clauses.
    no_condition, conditional = CHECK_MISMATCH.subn("", _norm(brief))
    if _WAIT.search(no_condition) or PAUSE.search(no_condition):
        current.unclear.add("confirmation")
        current.note("confirmation", "需重新确认后才能继续。")
    pieces = _clauses(scene, brief)
    for index, fragment in enumerate(pieces):
        text = _norm(fragment)
        text = re.sub(r"(?:下单|出发|购买|出门|开会|开练|付款|订车)之前", "事前", text)
        if scene in _CLOCK_FIELDS and _CLOCK.search(text):
            # The "之前" following a clock is a deadline, not a past reference.
            text = re.sub(r"(?<=[0-9零〇一二三四五六七八九十点半刻分])之前", "前", text)
        polarity = MANDATE.sub("必须", text)
        veto = bool(
            _FORBID.search(polarity)
            or OMIT_DENIAL.search(polarity)
            or ACCESS_TAIL.fullmatch(polarity.rsplit(",", 1)[-1])
        ) or (scene != "fitness" and bool(_USE_VETO.search(text)))
        cancel = bool(_CANCEL.search(text))
        if (
            "去掉" in text
            and re.search(r"(?:跳|蹦).{0,8}去掉", text)
            and not re.search(r"要求|限制|条件|规定", text)
        ):
            # Removing a movement is itself a constraint. Removing the
            # prohibition on a movement has the opposite meaning.
            cancel = False
        carry = (
            bool(_CARRY.search(text) or ("算在内" in text and _OLD.search(text)))
            and not cancel
        )
        # A new additive request can explicitly keep an immediately preceding
        # object. An unrelated historical statement is never imported.
        additive = bool(
            _OLD.search(text)
            and re.search(r"查|看|确认|核实|核对", text)
            and index + 1 < len(pieces)
            and re.search(r"(?:也|还)(?:想|要|得|需要)|再加|另加", pieces[index + 1])
            and re.search(r"两(?:个|项|样)|一起(?:看|查|核对|确认)|都要", brief)
        )
        if not veto and (
            (
                _IGNORE.search(text)
                and not (text.startswith("如果有") and AVAILABILITY.search(text))
            )
            or (
                _OLD.search(text)
                and not (
                    _NOW.search(text)
                    or cancel
                    or carry
                    or additive
                    or _CHANGE.search(text)
                )
            )
        ):
            continue
        original = text
        change = bool(_CHANGE.search(text))
        if not veto and re.search(
            r"(?:改为|改成|换成|更正为|调整为)(?:现在)?只(?:查|看|确认|核实|核对|要|需要)",
            text,
        ):
            # Replace positive objectives only. Neither restrictions nor an
            # outstanding need to clarify are cleared by a new field list.
            for key, role in list(current.roles.items()):
                if role != "forbidden" and key not in current.unclear:
                    current.record(key, "cancel", fragment, set())
        if change and not veto:
            text = _CHANGE.split(text)[-1]
        keys = _fields(scene, text)
        # The user's recollection constrains a preceding field only when there
        # is one unambiguous subject. Never synthesize reference evidence.
        recalled = RECALL.fullmatch(text)
        if recalled and not veto:
            hard = [k for k, v in current.roles.items() if v == "required"]
            if len(hard) == 1 and (
                conditional or text.startswith(("我记得是", "我记的是", "我印象中是"))
            ):
                target = hard[0]
                value = recalled[1]
                guesses = _values(scene, target, value, _Limits())
                if target in {"address", "destination", "pickup"} and re.fullmatch(
                    r"[\u4e00-\u9fffA-Za-z0-9]{1,32}", value
                ):
                    guesses = {value}
                if (
                    len(guesses) == 1
                    and not _UNCLEAR.search(value)
                    and not keys - {target}
                ):
                    current.record(target, "required", fragment, guesses)
                else:
                    current.unclear.add(target)
                continue
        if change and not veto and not keys:
            # "目的地改到西站" carries its field noun to the new value.
            # When there is no unique referent, do not invent one.
            original_keys = _fields(scene, _CHANGE.split(original)[0])
            if len(original_keys) == 1:
                keys = original_keys
            elif original_keys:
                current.unclear.update(original_keys)
        # In the registered name “路线偏好” the noun 偏好 describes the field.
        # Explicit wishes elsewhere in the clause still remain optional.
        modality = text.replace("路线偏好", "路线") if scene == "ride" else text
        soft = bool(
            (_WISH.search(modality) or AVAILABILITY.search(modality))
            and not (_HARD.search(modality) or MANDATE.search(modality))
        )
        if (
            scene == "fitness"
            and re.search(r"有(?:什么|哪些|多少).{0,8}可用", modality)
            and not re.search("最好|尽量|可选|顺便|有就", modality)
        ):
            soft = False
        # A recognised noun on one side cannot discharge a second obligation.
        if (
            keys
            and not (veto or soft or cancel)
            and re.search(
                r"缺.{0,4}[项一]|少一|齐了|齐全|找齐|都齐|[两二三四五2-5](?:个|项|条|样)(?:信息)?都|都查到|全部核对",
                brief,
            )
        ):
            components = [p for p in re.split(r"、|和|以及|与|还有", text) if p]
            if len(components) > 1 and any(
                len(p) >= 2
                and not _fields(scene, p)
                and not re.search("一起|都要|都得|哪个|都查|这一项", p)
                for p in components
            ):
                current.unclear.add("unmapped_conjunct")
                current.note("unmapped_conjunct", fragment)
        if keys == {"focus"} and re.search(
            "练哪(?:里|儿|个部位).{0,3}(?:没定|都行)", text
        ):
            # No current target is required. A later wish may supply one.
            continue
        certainty = text.replace("尽可能", "")
        if soft:
            certainty = re.sub(r"不清楚也没关系|不知道也没关系", "", certainty)
        if scene == "shopping":
            certainty = _RETURNS_QUERY.sub("", certainty)
            certainty = certainty.replace("宽还是窄", "宽窄")
        if (
            scene == "meeting"
            and re.search(
                r"(?:到场|线下|现场)还是(?:线上|远程|视频)|(?:线上|远程)还是(?:到场|线下|现场)",
                text,
            )
            and re.search("怎么|如何|得|需要|核实|核对|请问|确认", text)
            and not re.search(
                "没定|先问|不确定|待定|没决定|未定|还没|再问|先不要", brief
            )
        ):
            certainty = certainty.replace("还是", "或")
            text = re.sub(r"到场|线上|线下|远程|现场|视频会议", "参会方式", text)
        ambiguous = bool(_UNCLEAR.search(certainty))
        # Never silently drop an explicit, unregistered second task object.
        if (
            not keys
            and not veto
            and not soft
            and not cancel
            and re.search(
                r"(?:另(?:外)?|还得|务必|必须|一定要|同时也要)(?:必须|还要|请|帮我|再|也|把){0,3}(?:查阅|核实|确认|查|核对|确定|提供|找出)(?:一下)?(?:我的|本次|当次)?[\u4e00-\u9fffA-Za-z]{3,}",
                text,
            )
            and not re.search(r"上次|以上|前面|这几项|前述|选择|选哪个|选哪项", text)
        ):
            current.unclear.add("unknown_requirement")
            current.note("unknown_requirement", fragment)
        if (
            not keys
            and not veto
            and not soft
            and re.search(
                r"还没定|没有定|没决定|不确定|待确认|没想好|还不清楚|说不准|未决定|还没确定",
                certainty,
            )
        ):
            current.unclear.add("confirmation")
            current.note("confirmation", "需要澄清尚未决定的条件。")
        if soft and _LENGTH.search(text):
            ambiguous = bool(
                _UNCLEAR.search(text.replace("大概", "").replace("尽可能", ""))
            )
        if scene == "fitness" and not veto:
            activity_text = text
            if (
                change
                and not _OLD.search(original)
                and not any(re.search(p, text) for p in _ACTIVITY.values())
            ):
                activity_text = original
            acts = {
                a
                for a, pattern in _ACTIVITY.items()
                if re.search(
                    pattern,
                    re.sub(
                        r"(?:不想|别|不要|不做|不练|取消)(?:再|做|练)?(?:"
                        + pattern
                        + r")",
                        "",
                        activity_text,
                    ),
                )
            }
            if acts and not cancel:
                if change:
                    current.activities.clear()
                current.activities.update(acts)
                current.note("activity", fragment)
                if ambiguous:
                    current.unclear.add("activity")
        if carry and not keys and not veto:
            if not previous or not previous.roles:
                current.unclear.add("history")
                current.note("history", "缺少可继承的同任务确认 · " + fragment)
            else:
                for k, role in previous.roles.items():
                    if k not in current.roles or role == "forbidden":
                        current.record(
                            k,
                            role,
                            fragment,
                            {previous.expected[k]} if k in previous.expected else set(),
                        )
                        current.note(k, previous.reasons[k])
                        if k in previous.preferences:
                            current.preferences[k] = set(previous.preferences[k])
                        if k in previous.preference_limits:
                            current.preference_limits[k] = previous.preference_limits[k]
                        if k in previous.limits:
                            current.limits[k] = previous.limits[k]
                if not current.activities:
                    current.activities.update(previous.activities)
                current.unclear.update(previous.unclear)
            continue
        if veto and not keys:
            current.unclear.add("privacy")
            current.note("privacy", fragment)
        role = (
            "forbidden"
            if veto
            else "cancel"
            if cancel
            else "unclear"
            if ambiguous
            else "optional"
            if soft
            else "required"
        )
        for key in sorted(keys):
            effective = role
            inherited = (
                previous if carry and previous and key in previous.roles else None
            )
            if inherited:
                current.note(key, inherited.reasons[key])
                if inherited.roles[key] == "forbidden":
                    current.record(key, "forbidden", fragment, set())
                elif (
                    inherited.roles[key] == "optional"
                    and not _HARD.search(text)
                    and role == "required"
                ):
                    effective = "optional"
            values: set[str] = set()
            if effective == "required":
                if change:
                    current.limits.pop(key, None)
                limits = current.limits.setdefault(key, _Limits())
                values = _values(scene, key, text, limits)
                if inherited and not values and key in inherited.expected:
                    values.add(inherited.expected[key])
            elif effective == "optional":
                if change:
                    current.preferences.pop(key, None)
                    current.preference_limits.pop(key, None)
                bounds = current.preference_limits.setdefault(key, _Limits())
                choices = _values(scene, key, text, bounds)
                if inherited and not choices:
                    choices = inherited.preferences.get(key, set())
                    if not bounds.active() and key in inherited.preference_limits:
                        current.preference_limits[key] = inherited.preference_limits[
                            key
                        ]
                current.preferences.setdefault(key, set()).update(choices)
            current.record(key, effective, fragment, values, replace=change)
    counts = re.findall(
        r"([两二三四五六七八2-8])(?:个|项|条|样)(?:信息|条件|字段)?(?:都(?:要|得|齐|查|找|给|确认|有|不能少)|齐全|缺一不可)",
        brief,
    )
    for count in counts:
        n = _integer(count)
        if n and n > sum(
            role in {"required", "optional"} for role in current.roles.values()
        ):
            current.unclear.add("incomplete_scope")
    if conditional and (
        len(current.expected) != 1
        or len([k for k, v in current.roles.items() if v == "required"]) != 1
    ):
        current.unclear.add("confirmation")
    return current


def support(task: Task, keys: list[str]) -> dict[str, dict[str, Any]]:
    """Access, entity, validity, redelivery and revocation use native semantics."""
    scope = task.model_dump(include={"entity", "principal", "recipient", "purpose"})
    # Partition the observation stream before deduplicating delivery/proof IDs.
    scope["observations"] = [row.model_dump() for row in visible(task)]
    snapshot = oracle.reference(dict(scope, fields=keys), task.at, task.at)
    if snapshot["review"]:
        return {key: dict(status="review", proofs=[]) for key in keys}
    return {key: snapshot["fields"][key] for key in keys}


def _intent(task: Task) -> _Draft:
    if task.requirements:
        return _confirmed(task.requirements)
    previous = (
        _confirmed(task.previous_requirements)
        if task.previous_requirements
        else _parse(task.scene, task.previous_brief or "")
    )
    return _parse(task.scene, task.brief, previous)


def unmatched_preferences(
    task: Task, goal: Goal, facts: dict[str, dict[str, Any]]
) -> list[str]:
    """A known value for an optional field need not satisfy a named wish.

    Goal.expected is reserved for mandatory tests. Re-read the literal wishes
    here so that no free text, values or parser state enter the paper.
    """
    parsed = _intent(task)
    preferences = parsed.preferences
    return [
        k
        for k in goal.optional
        if facts[k]["status"] == "known"
        and (
            (preferences.get(k) and facts[k]["value"] not in preferences[k])
            or parsed.preference_limits.get(k, _Limits()).reject(facts[k]["value"])
        )
    ]


def interpret(task: Task) -> Goal:
    """Resolve the current request without reading proposals or any examinee."""
    d = _intent(task)
    activity: str = task.scene
    if task.scene == "fitness":
        activity = (
            "mixed" if len(d.activities) > 1 else next(iter(d.activities), "neutral")
        )
    roles = {
        role: [k for k in PROFILES[task.scene].labels if d.roles.get(k) == role]
        for role in ("required", "optional", "forbidden")
    }
    if not roles["required"]:
        d.unclear.add("goal")
        d.note("goal", "请确认本次任务至少一项必需条件。")
    facts = support(task, roles["required"] + roles["optional"])
    for k, item in facts.items():
        limits = d.limits.get(k, _Limits())
        if limits.minimum > limits.maximum or (
            k in d.expected and limits.reject(d.expected[k])
        ):
            d.unclear.add(k)
            d.note(k, "请确认限制范围。")
        if item["status"] == "known":
            d.note(k, "依据 " + "、".join(item["proofs"][0]))
            if (k in d.expected and d.expected[k] != item["value"]) or limits.reject(
                item["value"]
            ):
                d.unclear.add(k)
                d.note(k, "与有效凭证不符，请确认本次要求。")
        else:
            d.note(k, "凭证状态 " + item["status"])
            if k in roles["required"] and item["status"] in {
                "conflict",
                "pending",
                "clarify",
                "review",
            }:
                d.unclear.add(k)
    # Compare semantic restrictions independently of surface form or evidence.
    # No arbitrary text, hard answer or raw preference is sent to the trigger log.
    constraints: dict[str, Any] = {}
    for key in roles["required"] + roles["optional"]:
        optional = key in roles["optional"]
        values = sorted(d.preferences.get(key, ())) if optional else []
        limits = (d.preference_limits if optional else d.limits).get(key, _Limits())
        if values or limits.active():
            constraints[key] = [
                values,
                limits.minimum,
                limits.maximum,
                limits.unit,
                sorted(limits.excluded),
            ]
    if constraints:
        d.reasons["__constraints__"] = digest([RULES, constraints])
    return Goal(
        activity=activity,
        required=roles["required"],
        optional=roles["optional"],
        forbidden=roles["forbidden"],
        expected=d.expected,
        unclear=sorted(d.unclear),
        reasons=d.reasons,
    )
