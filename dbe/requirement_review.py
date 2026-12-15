"""C2 checklist. Interpret the current instruction without any proposals or answers.

This is an independent, bounded Chinese grammar. A field mention, a prohibition
on retrieving it, and a requested *value* such as no jumping are distinct.
Observation text is never fed into the grammar and cannot create a requirement.
"""

import re
from dataclasses import dataclass, field
from typing import Any
from unicodedata import normalize

from . import oracle
from .c2_values import CLOCK, COUNT, MONEY, NUMBER, UnsupportedValue, quantitative
from .context_profiles import PROFILES
from .context_types import Requirements, Task
from .question_alignment import render_context_question
from .r3_contract import Goal
from .scenarios import compile_scenario

RULES = "c2-checklist/7"
Row = dict[str, Any]

# Only the field schema is shared. These terms have local service semantics.
_UPPER = r"上肢|上半身|上身|肩|胳膊|手臂|上臂|小臂|肱[二三]头肌"
_LOWER = r"下肢|下半身|下身|腿|臀部"
_GROUP = r"逐组|按组|分组|每一?组|每做一组|组间|组前|组后|下一组|一组一组|一组组"
_ASSIST = r"搭档|搭子|陪练|伙伴|同伴|协助|队友|搭把手|(?:他人|别人|有人|其他人|任何人)(?:配合|帮忙|帮我|协助|一起)"
_SOLO = r"单人|独自|独练|独立完成|自己(?:就)?(?:一人|练|做|完成|在家|用|拿|来|搞定|能搞定|能完成)|[一1]个?人|只[有剩]?我"
_PAIR = r"双人|[两二2]个?人|俩人|结伴|搭伴|两位"
_JUMP = r"跳(?!过)|蹦|腾空|离地|低冲击|高冲击|冲击动作"
_QUIET = r"安静|静音|无声|吵|轻声|小声|扰民|扰邻|打扰|出声|静悄悄|影响(?:到)?(?:邻居|楼下|他人|别人|孩子|家人)"
_ACTIVITY = {
    "strength": re.compile("力量|增肌|抗阻"),
    "cardio": re.compile("有氧|心肺|耐力|跑步"),
    "mobility": re.compile(
        r"拉伸|柔韧|舒展|伸展|灵活性|活动度|关节活动|活动(?:一下)?(?:肩|关节|胳膊)"
    ),
    "mixed": re.compile(r"综合|混合|混搭|几种练法"),
}

# Interrogative constructions apply at the task level. Keep a question
# about the pickup location separate from a question about the destination.
_WHERE = r"(?:哪儿|哪里|哪边|哪处|何处|什么地方|哪个地方|什么位置|哪个位置)"
_HANDOVER = (
    r"(?:如何|怎么(?:样)?|怎样|(?:以|用)(?:什么|何种|哪种)方式)"
    r"(?:把餐|把它)?(?:交接|交给|交到|交付|拿餐|取餐|接餐|收餐|递给|领取|拿到|拿|接收)"
    r"|(?:交给|递给|交到)(?:我|顾客|本人)(?:手里|手上)?的?(?:方式|方法)"
)
_CATEGORY = r"(?:哪种|哪类|什么类型|什么种类|什么类别|哪个类别|哪一类|哪一种)"
_DIMENSIONS = {
    "fitness": {
        "minutes": r"时长|耗时|总长|持续时间|(?:预留|留|练|有|腾出|可以练|训练|安排)多久|多久能练完|能练多久|多少时间|练几分|(?:腾|抽|留)(?:得)?出多久|时间(?=不太?在意|随便|随我|不限)|训练时间|可用时间|练多久|练多长|多长时间|多少分钟|几分钟|[0-9零一二两三四五六七八九十百]+(?:分钟|分鍾|小时|刻钟)|半小时|一个小时",
        "place": r"地点|场地|场所|位置|在哪|哪里练|在家|家里|家中|居家|家练|健身房|户外|室外|公园|办公室|室内",
        "equipment": r"器材|器械|(?:能|可以)?用(?:什么|啥|哪些)(?:来)?练|装备|设备|(?:什么|哪些|哪种)(?:可用的)?工具|(?:健身|运动|训练|锻炼)(?:用的|辅助|用)?(?:工具|用具|用品)|辅助工具|弹力带|阻力带|拉力带|哑铃|杠铃|瑜伽垫|徒手|自重",
        "mode": rf"动作限制|动作禁忌|(?:不能|不可|不宜|不适合)做(?:的|什么|哪些)动作|哪些动作(?:禁做|不能|不宜)|限制动作|禁做|禁止动作|忌做|动作要求|{_JUMP}|深蹲|弓步",
        "noise": rf"音量|噪[音声]|{_QUIET}|动静|声音|声响|大声|发声|高声",
        "partner": rf"人数|几人|几个人|多少人|谁(?:来|能|会|跟我|和我)?(?:一起|搭伙)(?:练|训练|做)|谁陪我练|{_ASSIST}|{_SOLO}|{_PAIR}|多人",
        "focus": rf"部位|肌群|练(?:哪儿|哪里|哪一块|哪块|哪个部分)|{_UPPER}|{_LOWER}|全身|核心|胸肌|腹部|腰背",
        "format": rf"提示|提醒|讲解|{_GROUP}|组数|分段|分步|说明方式|口令|倒计时",
    },
    "breakfast": {
        "address": rf"地址|地点|送哪|送到哪|哪里收|放哪|(?:到|在|从)?{_WHERE}(?:去)?(?:收餐|取餐|拿餐|拿|取|收)|(?:送到|送至|送达|送去|送){_WHERE}|送去|公司前台|取餐柜|送往|收餐点|收货点|(?<!几点)(?<!几点能)(?<!多久)(?<!时候)送到(?!时间|几点|期限|为止|[0-9零一二两三四五六七八九十])",
        "milk": r"奶|乳品|乳制品",
        "deadline": rf"几点|最晚|截止|(?:什么时候|何时)(?:能|要|得|可以)?(?:送|到|拿到)|送达时间|送到时间|配送时间|多久送到|送餐时间|准时|送达时限|送达期限|{CLOCK}",
        "budget": rf"预算|上限|价钱|价格|费用|花费|(?:花|用|付|能花|可花)多少|最多花|能用多少钱|多少钱|花销|开销|限额|总价|{MONEY}",
        "note": r"备注|留言|叮嘱|门铃|特别说明",
        "contact": rf"{_HANDOVER}|交接|取货方式|收货方式|取餐方法|收餐方法|交付方法|交到手上|交餐方式|拿餐方式|领取方式|免接触|无接触|自取|怎么取|取餐方式|交付方式|收餐方式",
        "flavor": r"口味|甜度|糖|口感|味道|辣",
        "invoice": r"发票|票种|开票|电子票|票据",
    },
    "ride": {
        "pickup": rf"哪(?:里|儿)?接(?:我|人|车|乘客|$|、)|(?:去|到|从)(?:{_WHERE}|哪)(?:来|去)?(?:接|等|集合|上车)|上车(?!型|种|费|辆|价|款|资|票)|(?:在哪(?:里|儿)?|{_WHERE})(?:来|去|能)?(?:集合|碰面|见面|(?:等|接)(?:我|人|车|咱们|乘客))|等车点|候车(?:处|地点|位置)|接车|接人|接驾|接单地点|接送点|接我|来接|乘车地点|乘车点|出发点|出发地|起点|始发地|哪里出发|从哪|集合地点|定位|商场[东西南北]门",
        "destination": rf"终点|目的地|目的站|(?:送往|送到|送去|送至|抵达|前往|去|到|往|送)(?:{_WHERE}|哪)(?!(?:里|儿|边|处|个地方)?(?:来|去)?(?:接|等|碰面|集合|上车))|下车|落客|抵达地点|到达地|到达地址|[东南西北]站|机场|火车站|高铁站",
        "arrive": rf"到达时间|抵达时间|最晚|几点(?:得|要|能|才|必须)?(?:到|抵达)|何时到|何时抵达|什么时候到|何时能到|多久能到|到达时限|抵达时限|到站时限|到站期限|到站时间|到站时刻|到达时刻|抵达时刻|到达期限|抵达期限|到达截止|限时|{CLOCK}",
        "budget": rf"预算|车费|路费|车资|打车费|车价|费用上限|价钱|价格|费用|金额|多少钱|上限|花销|开销|限额|总价|{MONEY}",
        "car": r"车型|车种|车辆类型|什么车|用车类型|车的类型|车的级别|车辆档次|车档|车款|标准车|专车|快车|商务车|经济型|舒适型|网约车类型",
        "baggage": r"行李|箱子|登机箱|大件|皮箱|拉杆箱|旅行箱|随身物品|随身的包|后备箱|携带物|带了?几个箱",
        "riders": rf"(?<!接)乘客|人数|几个人|几位|几人|多少人|多少位|共几名|同行者|谁同行|同行的?人|多少乘客|同行几人|乘坐人数|同乘人数|载客量|乘员|{COUNT}|单人|双人|独自|仅我|只[有剩]?我|我自己|独乘|独行|我俩|我们俩|俩人",
        "route": r"路线|线路|收费路|收费段|过路费|过桥费|高速|怎么走|走哪|路径|行驶偏好|绕行|途经|经停|经过哪|走法",
    },
    "shopping": {
        "size": rf"穿多大|几码|穿几码|穿几号|尺码|鞋码|码数|欧码|英码|美码|多大码|{NUMBER}码|尺寸",
        "budget": rf"预算|价钱|价格|金额|价位|花多少|多少钱|最高花|最高价|价格区间|一共多少|价款|最多花|费用|上限|花销|开销|限额|总价|{MONEY}",
        "item": rf"商品类型|品类|类别|什么类型|何种类型|(?:属于|买的?是|选的?是){_CATEGORY}|买什么|买啥|买{_CATEGORY}|{_CATEGORY}(?:东西|物件|物品|商品|货品|产品|鞋子?)|商品种类|鞋型|鞋种|跑鞋|球鞋|运动鞋|哪种鞋",
        "color": rf"颜色|配色|色系|(?:什么|哪款|{_CATEGORY})色|[黑白灰蓝红绿黄紫橙粉]色",
        "brand": r"品牌|牌子|厂牌",
        "returns": r"退换|退货|换货|售后|退款|能退|能换|可退|可换|退不退|换不换|退得了|换得了|退回去",
        "deadline": r"到货|送达|什么时候到|哪天(?:能|会|可|可以)?到|几号到|何时到|收货时间|收货日期|交货期|(?:周|星期)[一二三四五六日天]前",
        "width": r"鞋楦|脚是(?:宽是窄|窄是宽)|楦头|楦头宽窄|(?:脚掌?|鞋子?|前掌)(?:是|有|要)?(?:多宽|宽窄|宽不宽)|脚宽|宽度|宽楦|窄楦|楦型|鞋宽|鞋子?宽窄|楦宽|脚掌宽",
    },
    "meeting": {
        "room": r"地点|会议室|会场|开会地点|在哪|哪里开|哪儿开|哪间|哪座|几号房|场地|房间|(?:碰头|开会|会议|见面|参会)(?:的)?(?:地方|位置|地址|场所)|开会去哪|去哪里开会|会址",
        "start": rf"开始时间|几点|何时开|什么时候开|开会时间|开始时刻|会议时间|开会时刻|开场时间|起始时间|{CLOCK}",
        "topic": r"议题|主题|话题|(?:谈|讨论|聊|商量|讲|研究)(?:点|些|的|一下)?(?:啥|什么|哪些|哪件事)|会议内容|季度评审|讨论内容|要谈的事",
        "duration": r"时长|多久|多长时间|多少时间|分钟|小时|持续时间",
        "format": r"会议方式|到场|参会方式|会议形式|参会形式|线上|线下|远程|现场|视频会议",
        "organizer": r"主持|负责人|谁来开|谁召集|组织者|召集人|组织人|谁来组织|谁组织",
        "material": r"材料|附件|文档|资料|文件|季度汇总",
        "agenda": r"议程|日程|议事顺序|流程|环节|先后顺序|顺序",
    },
}
_PATTERNS = {
    scene: {key: re.compile(expr) for key, expr in keys.items()}
    for scene, keys in _DIMENSIONS.items()
}
# Value constraints need corroboration even if the dimension itself is known.
# Explicit equality only. Unsupported constraints go to clarification.
_VALUES = {
    "place": {
        "在家|家里|家中|居家|家练": "家",
        "健身房": "健身房",
        "室外|户外": "户外",
        "公园": "公园",
        "办公室": "办公室",
    },
    "equipment": {
        "弹力带|拉力带|阻力带": "弹力带",
        "哑铃": "哑铃",
        "杠铃": "杠铃",
        "瑜伽垫": "瑜伽垫",
        "徒手|自重": "无器材",
    },
    "focus": {
        _UPPER: "上肢",
        _LOWER: "下肢",
        "核心": "核心",
        "全身": "全身",
        "腹部": "腹部",
    },
    "format": {_GROUP: "分组提示", "线上|远程": "线上", "现场|线下": "现场"},
    "address": {"公司前台": "公司前台", "东门取餐柜": "东门取餐柜"},
    "milk": {"燕麦奶": "燕麦奶", "牛奶": "牛奶", "豆奶": "豆奶"},
    "contact": {"自取": "自取", "无接触|免接触": "免接触"},
    "flavor": {"少糖": "少糖", "无糖": "无糖", "全糖": "全糖"},
    "pickup": {f"商场{d}门": f"商场{d}门" for d in "东西南北"},
    "destination": {
        s: s for s in ("南站", "北站", "东站", "西站", "机场", "火车站", "高铁站")
    },
    "car": {s: s for s in ("标准车", "快车", "专车", "商务车", "经济型", "舒适型")},
    "item": {"跑鞋": "跑鞋", "球鞋": "球鞋", "运动鞋": "运动鞋"},
    "color": {f"{c}色": f"{c}色" for c in "灰黑白红蓝绿黄紫橙粉"},
    "width": {"宽楦": "宽楦", "窄楦": "窄楦"},
    "returns": {"支持退换|可退换": "支持退换", "不支持退换|不可退换": "不支持退换"},
    "invoice": {"电子票|电子发票": "电子票", "纸质票|纸质发票": "纸质票"},
    "note": {"请勿按门铃|不要按门铃|别按门铃": "请勿按门铃"},
    "topic": {"季度评审": "季度评审"},
    "material": {"季度汇总": "季度汇总"},
    "organizer": {"项目负责人": "项目负责人"},
    "agenda": {"汇报后讨论": "汇报后讨论"},
}
_PAST = re.compile(
    r"最初|起初|先前|上回|上次|(?<!下单)(?<!购买)(?<!开会)(?<!出发)(?<!付款)(?<!训练)(?<![0-9一二三四五六七八九十点时刻半分])之前|昨天|原先|原来|原本|过去|以前|曾经|此前|前次|上一回|刚才|上节课|本来"
)
_KEEP = re.compile(
    r"仍|照旧|保留|沿用|延续|继续|本次也|也得|也要|照常|继续生效|算数|算在内|依然|照算|别忘|别漏|不变|照办|还得|还要|还算|有效|照样|遵守|按上次|照上次"
)
_CANCEL = re.compile(
    r"(?:先|暂时)?放一边|我自己(?:挑|选|决定)|先搁置|取消|撤掉|(?:先|暂时|现在)?不用了|废除|作废|解除|不再要求|不再限制|不再算|不用再|不算数|不作数|不用遵守|不必遵守|不再有效|不再需要|不算了|不用管|放开"
)
# Negating the omission of a field is a mandate, not a prohibition.
# Keep this at the clause level so it also works for lists and postfixes.
_NO_OMISSION = re.compile(
    r"(?:千万|绝对|可千万|可|绝)?(?:不要|不能|不许|不得|别|不可|禁止|勿|切勿|不准)"
    r"(?:再|给我|把这项)?(?:遗漏|漏掉|漏了|漏写|漏查|忘掉|忘记|省略|省掉|跳过|忽略|落下|漏)(?:掉|了)?"
)
_OPTIONAL_IF_AVAILABLE = re.compile(
    r"(?:有(?:记录|资料|信息|数据|结果)|方便(?:查|看|核实|核对)?)的?(?:话|就)|不是必填|不清楚也没关系|暂时没有不要紧|"
    r"(?:如果|假如|要是|碰巧|恰好|正好|若|只在)(?:能|可|有|查到|找到|知道|方便)|"
    r"(?:如果|若|要是)?(?:查|找|拿|看|读|调)不到.{0,10}(?:就算|无妨|也行|不影响|没关系)|"
    r"(?:能|可|可以)?(?:查|核|看|找|拿|获|读|取|调)(?:得)?到(?:的话)?(?:就|再|才|也|顺)|"
    r"(?:有|齐全|可用|方便|现成)(?:的)?话(?:就|再|也|顺|捎)|"
    r"(?:查不到|找不到|拿不到|读不到|没有|缺了?|(?<!多)少了?|缺失)(?:这项|这个)?(?:也|都)?(?:没关系|没事|无妨|可以|行|可|不影响|照常|照办)"
)
_CHOICE = re.compile(
    r"二选一|两者选一|只选其一|只能选一|尚未选择|还没选|不知道(?:该|要)?选|"
    r"(?:先|得|需要)(?:问我|问清|确认)(?:要)?(?:选哪|哪一个|哪一项)|"
    r"只(?:查|看|核实|确认|核对).{1,28}(?:还是|或(?:者)?)只(?:查|看|核实|确认|核对)"
)
_PRIVACY = (
    r"(?:保密|隐私|私密|私事|不对外公开|仅自己可见|仅本人可见|只给我看|不要公开)"
    r"|(?:别|勿|不许|不准|不允许|不可以|不可|请勿|禁止|拒绝|严禁|不能|不得|不要|无需|不用|不)"
    r"(?:再|向外|往外|对外|往外面|给别人|随单|另外|额外|直接)?"
    r"(?:呈现|查看|核实|核对|读取|索要|检查|采集|获取|调取|调阅|检索|索取|索要|调用|查阅|搜集|查询|收录|拉取|导出|分发|回传|读出|外传|外发|传出|发出(?!声|动静|噪)|发送|传送|转交|转发|附上|附带|附加|附在|公布|透露|提及|写出|写上|写进|写入|列出|带出|共享|分享|展示|显示|公开|发给|下发|披露|泄露|上传|同步|传递|发(?!票|出声|出动静|出噪|声)|传(?!统))"
)
# Only a single, immediately preceding field may be the implicit object.
_VETO_FRAGMENT = re.compile(
    rf"(?:请|也|这个|这一项|这项|它|这条|先|就)*(?:{_PRIVACY})(?:出去|出来|来|去|给别人|给他人|了|吧|哦|啊|的)*"
)
_PENDING = re.compile(
    r"还?不确定|还在犹豫|先想想|先问我指哪|先跟我确认再|问过我再|暂停调取|任何.{0,8}(?:都)?先别查|先等等|先搁|暂不开放|不同意.{0,10}任何|先不允许|拿不准|说不准|没(?:有)?(?:定下?来?|确定|想清楚|想好|决定|说准|确认|谈妥|敲定|选好)|"
    r"未(?:决定|定(?!义)|确定|确认|敲定)|尚未定|待定|暂缓|等(?:我|我们)(?:再)?(?:确认|定|决定|选|想好)|"
    r"(?:先|暂时|目前)(?:别|不|不要)(?:给(?:我)?(?:结果|答案|结论)|定|确定|下结论|选|挑|操作|作决定|提交|下单|输出|回复|推荐)"
)
_FORBID = re.compile(
    rf"(?:{_PRIVACY})|"
    r"未经.{0,5}允许|不允许(?:你|他|她)?(?:查|读|访问|看|用)|没获批|未获批|未经批准|禁用|拒绝共享|不愿透露|不希望(?:查询|共享|发送|核对|显示|读取)|"
    r"(?:不要|不许|别|勿|禁止|不得|不能|不准|不可)(?:给|让)(?:司机|商家|平台|他人|别人|任何人|第三方)(?:看到?|读到?|知道|了解|获取|接收|访问)|"
    r"(?:不要|不许|别|勿|禁止|不得|不能|不准|不可)(?:把|将|给)(?=.{1,24}(?:告诉|告知|发给|传给|外传|共享|发送|提供|透露|披露|展示|交给|上传|公开|分享|同步|显示))|"
    r"(?:别|不要|不可|禁止|不能|不许|不准)(?:往外说|告诉|说出去|发出去)|未授权|禁止收集|拒绝访问|"
    r"(?:撤回|撤销|收回|取消)(?:对|我的)?(?=.{0,20}(?:授权|权限|许可|同意))|(?:撤权|停用|拒绝授权|禁止访问|禁止外传)|"
    r"(?:不再|停止|禁止|不许|不可|不要|不准|不能|不得|别|勿|拒绝)(?:向[^、]{1,8})?(?:共享|外传|透露|授权|同步|使用|传输|告知|告诉|上传|转交|转发|读取|发给|下发)|"
    r"(?:不(?:要|许|准|用|必|需|需要|得|可|能)?|禁止|别|勿|严禁|无需)(?:再|去|给我|向我|额外|另外|主动|提供|考虑|使用)?(?:看|收集|核对|读取|记录|读|查|问|询问|获取|提供|确认|带上|展示|透露|分享|发送|传递|带出|传|提及|涉及|用到|参考|收|采集|输出|了解|披露|包含|提取|推送|公开|展示|考虑|打听|给出|访问|使用)|忽略|跳过|屏蔽|不授权|保密|不提供|禁止收录"
)
_SOFT = re.compile(
    r"要是(?:还)?(?:知道|查到|能|看到|找到)|碰巧能|正好能|顺手|顺道|顺路|方便时|要是方便|若方便|如果方便|有条件的话|最好|尽量|(?<!路线)(?<!行驶)偏好|偏向|可选|优先|希望|如果|要是能|要能|有机会|不强求|不强制|若有|若能|如有|顺便|顺带|可以的话|能否顺|倾向|喜欢|有条件|方便的话|有空|能用上|有就|有则|更想|尽可能"
)
_SUFFIX_SOFT = re.compile(
    r"能(?:查|带上|附上|提供|看到|确认)就(?:查|附上|带上|提供|说|告诉)|附加项|加分条件|仅作补充|补充项|额外偏好|顺手|顺便|顺带|捎带|顺道|看情况|视情况|有条件再|可考虑|不限|不硬性要求|更好|最好|也行|也可以|也成|就好|可以有|优先|不强求|不强制|非必需|不是必须|不是硬|非必须|可有可无|仅供参考|加分|都行|无所谓|随意|随我|有就|有则|不必强求|可选|不重要|随便|不太?在意|偏向|不硬卡|不一定|不是非|可用可不用|也能接受|也接受|越.{1,4}越好|为好|比较喜欢|更喜欢|更合|更省心|更方便|挺省事|很理想|最合适|比较合适|最方便|当然方便|不硬性|加分项"
)
_HARD = re.compile(
    r"必须|务必|强制|一定要|不可遗漏|缺一不可|必选|必填|一定|硬性|必需|只要|只能|至少|严格|请核对|请确认|还要|需要确认|不可缺|少不了|不能少|要保证"
)
_FIX = re.compile(
    r"改成|改为|更新为|修订为|改回|变为|调整为|改做|改到|改用|改练|调成|调到|更正(?:为|成)?|纠正(?:为|成)?|换成|换为|而是|应该是"
)
_RETRACT = re.compile("说错|算错|记错|搞错|口误|不对|更正一下")
_RELAX = re.compile(
    "不一定|没说一定|不强求|不强制|并非必须|不是非|不是硬性|没定|随便|可用可不用|可有可无|不重要"
)
_REMOVE = re.compile(
    "换掉|换成|替换|去掉|移除|剔除|删掉|避开|避免|去除|取消|全免|排除|不要|别安排|免掉"
)


def _values(key: str, phrase: str, scene: str) -> set[str]:
    numbers = quantitative(key, phrase, scene)
    if numbers is not None:
        return numbers
    if key == "equipment" and re.search(
        r"(?:不用|不带|没有|无|没带|不借助|不要|别用|无需)(?:任何)?(?:器材|器械|装备|设备)",
        phrase,
    ):
        return {"无器材"}
    if key == "format" and scene == "meeting":
        onsite = re.search("现场|到场|线下", phrase)
        remote = re.search("视频会议|远程|线上", phrase)
        if (
            onsite
            and remote
            and "还是" in phrase
            and not re.search("必须|一定|只能|要求", phrase)
        ):
            return set()
        if onsite or remote:
            return ({"现场"} if onsite else set()) | ({"线上"} if remote else set())
    if key == "format" and re.search(
        r"整(?:节|堂|场).{0,10}一次|只(?:提示|提醒)一次", phrase
    ):
        return {"单次提示"}
    if key == "partner":
        if re.search(_SOLO, phrase):
            if re.search(
                rf"(?:又要|还需要|或者|还是|同时要)(?:有)?(?:{_PAIR}|{_ASSIST})", phrase
            ):
                return {"单人", "双人"}
            return {"单人"}
        if re.search(
            rf"(?:别|不|无|没|禁止|避免|拒绝|无需|免).{{0,12}}(?:{_PAIR}|{_ASSIST})",
            phrase,
        ):
            return {"单人"}
        if re.search(rf"{_PAIR}|{_ASSIST}", phrase):
            return {"双人"}
    if key == "mode" and re.search(_JUMP, phrase):
        excluded = _REMOVE.search(phrase) or re.search(
            r"别|不|禁|无|避|免|勿|低冲击|谢绝|拒绝|忌|少安排", phrase
        )
        return {"无跳跃" if excluded else "跳跃"}
    if key == "noise":
        if re.search("大声|高声", phrase) and not re.search("别|不|禁|避免", phrase):
            return {"大声"}
        if re.search(_QUIET, phrase) or re.search(
            "控制|低|小|不能|别|不要|没有|降低|不得|不许", phrase
        ):
            return {"安静"}
    if key == "milk":
        # A field named in a checklist is a request to verify a category.
        # A request to use a specific ingredient still constrains the value.
        phrase = re.sub(
            r"牛奶(?=类型|种类|要求|选项|偏好|品种|选择|信息|哪种|用什么|用哪种|用的是|只能用)"
            r"|(?:核对|核实|确认|查|检查|看看|[和及与、])(?:一下|下)?牛奶(?=[、和及与]|$)",
            "",
            phrase,
        )
    if key == "room":
        return {f"会议室 {s.upper()}" for s in re.findall("会议室([A-Za-z])", phrase)}
    if key == "deadline" and scene == "shopping":
        return {
            f"周{d.replace('天', '日')}前"
            for d in re.findall(r"(?:周|星期)([一二三四五六天日])前", phrase)
        }
    if key == "destination":
        # A longer proper name ending in "南站" is not the same place.
        for station in re.findall(
            r"(?:去|到达|到|前往|目的地(?:是|为)?)([^、]{0,12}?(?:[东西南北]站|机场|火车站|高铁站))",
            phrase,
        ):
            if station not in _VALUES[key]:
                raise UnsupportedValue
    if key == "route":
        if re.search(
            r"避开|绕开|不走|别走|避免|不经|不经过|避让|不(?:要|能|许|可|得|准)走",
            phrase,
        ):
            if "高速" in phrase:
                return {"避开高速"}
            if re.search(r"收费路|收费段|过路费", phrase):
                return {"避开收费路段"}
        if re.search(
            r"走高速|走收费|经停|途经|绕行|免费路线|走国道|路程最短|时间最短", phrase
        ):
            raise UnsupportedValue
    if key == "baggage":
        if re.search("行李没有也(?:行|可|无妨|没事)", phrase):
            return set()
        if re.search(r"登机箱[一1](?:只|件|个)", phrase):
            return {"一个登机箱"}
        if re.search(
            r"(?:没有|没带|不带|无)(?:任何)?(?:箱子|行李|登机箱)|行李(?:不带|不用带|没有)",
            phrase,
        ):
            return {"无行李"}
        if re.search(
            r"(?<![0-9零一二三四五六七八九十])[一1](?:只|件|个)?登机箱", phrase
        ):
            return {"一个登机箱"}
        if re.search(rf"{NUMBER}(?:只|件|个)?(?:箱子|行李|登机箱|拉杆箱)", phrase):
            raise UnsupportedValue
    return {
        value
        for pattern, value in _VALUES.get(key, {}).items()
        if re.search(pattern, phrase)
    }


@dataclass
class _Checklist:
    roles: dict[str, str] = field(default_factory=dict)
    values: dict[str, set[str]] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    unclear: set[str] = field(default_factory=set)

    def record(
        self, key: str, role: str, values: set[str], source: str, replace: bool = False
    ) -> None:
        prior = self.roles.get(key)
        # A change to a value does not implicitly cancel an explicit data veto.
        if prior == "forbidden" and role != "forbidden":
            self.unclear.add(key)
            return
        if replace or role == "cancel":
            self.values.pop(key, None)
            self.roles.pop(key, None)
            prior = None
        if role == "cancel":
            self.reasons[key] = "restriction_cancelled"
            return
        if prior and prior != role:
            if "forbidden" in (prior, role):
                self.unclear.add(key)
                role = "forbidden"
            elif prior == "required":
                return
            else:
                self.values.pop(key, None)
        self.roles[key] = role
        self.reasons[key] = source
        if role != "forbidden":
            self.values.setdefault(key, set()).update(values)


def _role(phrase: str, index: int) -> str:
    if re.search("不需要核对.+了$", phrase) and not re.search("授权|隐私|保密", phrase):
        return "cancel"
    if _FORBID.search(phrase) or re.search(
        r"^(?:请)?(?:不要|不用|别|无需|不需要)(?:我的|本次)?(?:时长|地点|器材信息|参与人数|音量信息|提示|备注|发票|预算|行李信息|颜色|品牌|议程|附件|材料)",
        phrase,
    ):
        return "forbidden"
    if _CANCEL.search(phrase):
        # Cancelling an activity and cancelling its prohibition are opposites.
        if not (
            re.search(_JUMP, phrase)
            and "取消" in phrase
            and not re.search("不|禁|限制|规定|避免|约束", phrase)
        ):
            return "cancel"
    if _RELAX.search(phrase):
        return "optional"
    if _OPTIONAL_IF_AVAILABLE.search(phrase) and not _HARD.search(phrase):
        return "optional"
    before = phrase[:index]
    hard = max((m.end() for m in _HARD.finditer(before)), default=-1)
    soft = max((m.end() for m in _SOFT.finditer(before)), default=-1)
    # "告诉我 X 就好" limits scope to X. A preference marker before
    # the query still wins, as in "最好告诉我 X 就好".
    if (
        soft < 0
        and re.search(
            r"把|告诉我|查一下|查查|核对|核实|确认|告知|只想知道|给我看|只看|只查",
            before,
        )
        and re.search(r"就好(?:了)?$", phrase)
    ):
        return "required"
    if soft > hard or (_SUFFIX_SOFT.search(phrase[index:]) and hard < 0):
        return "optional"
    return "required"


# A prohibition on a service constraint cannot safely be treated as an
# affirmative request for the same fact. These need a clearer specification.
_UNRESOLVED = {
    "milk": re.compile(
        r"(?:不要|不加|不喝|不用|不含|不能喝|不能用|不许加|(?<!是)不是|无|禁用|忌)(?:任何)?(?:燕麦奶|豆奶|牛奶|乳制品|奶)|过敏"
    ),
    "contact": re.compile(r"(?:不想|不能|不要|不)(?:自取|免接触|无接触)"),
    "destination": re.compile(
        r"(?:别去|不去|不要去|不到|不能去|不要到|不是|别到)(?:[东西南北]站|机场|火车站|高铁站)|(?:从|在)(?:[东西南北]站|机场|火车站|高铁站)(?:上车|出发|接我)"
    ),
    "pickup": re.compile(
        r"(?:别在|不要在|不能在|不在|不是|别去)(?:商场)?[东西南北]门|(?:去|终点|目的地)(?:是|为)?商场[东西南北]门"
    ),
    "car": re.compile(
        r"(?:不想|不要|不坐|不叫|不能用|不许用|不用|不是)(?:标准车|快车|专车|商务车|经济型|舒适型)"
    ),
    "route": re.compile(
        r"(?:别|勿|禁止|不(?:要|能|许|可|得|准)?)(?:避开|绕开|避免)|不(?:许|能|要)不走"
    ),
    "riders": re.compile(rf"(?:不是|并非|不能是|不要)(?:{COUNT}|独自|单独|单人|双人)"),
    "item": re.compile(r"(?:不要|不买|不是|排除)(?:跑鞋|球鞋|运动鞋)"),
    "color": re.compile(
        r"(?:不买|不是|不喜欢|排除|不要|别选)(?:[灰黑白红蓝绿黄紫橙粉]色)"
    ),
    "width": re.compile(r"(?:不要|不是|别买|不选)(?:宽楦|窄楦)"),
    "room": re.compile(r"(?:不在|不要|不是|别在)会议室"),
    "partner": re.compile(
        r"(?:不许|不要|别|不能|禁止|并非|不是)(?:独练|独自|单人|一个人|不找)"
    ),
    "place": re.compile(
        r"(?:不许|不要|别|不能|禁止|不是|不)(?:在家|去健身房|居家|在户外)"
    ),
    "mode": re.compile(
        r"深蹲|弓步|不是不跳|不是不能跳|(?:不能|不许|不准|禁止)(?:不|去掉|取消|换掉|排除)"
    ),
    "focus": re.compile(r"只练肱|禁止动|不许动|不要练|不练|不做"),
    "format": re.compile(
        rf"(?:不许|禁止|别|不要|无需)(?:在)?(?:{_GROUP})(?:都)?(?:提示|提醒|叫)|(?:不要|不能|不参加|不是)(?:线上|线下|现场|远程)"
    ),
    "noise": re.compile(r"(?:禁止|不能|不要|不必|不许|不准)(?:保持)?(?:安静|静音)"),
}
_PRESENT = re.compile(
    r"今天|这回|这次|本次|现在|如今|目前|今日|这趟|今晚|这一次|这一回"
)


# These constraints cannot be expressed by currently registered fields. Even
# if another dimension matches, the reviewer cannot certify a complete brief.
_UNMODELED = {
    "ride": re.compile(
        rf"儿童座椅|轮椅|拼车|带宠物|可带宠物|宠物友好|带猫|带狗|只猫|只狗|途经点|中途停|多站|"
        rf"(?:上车|出发|接车|接驾)(?:时间|时刻|几点|时限)|几点(?:上车|接我|出发)|"
        rf"(?:{CLOCK})(?:半|一刻|三刻|{NUMBER}分?)?(?:来接|接我|上车|出发)|"
        rf"(?:出发|接驾|接我|上车)(?:定在|改为|在|是)?(?:{CLOCK})"
    ),
    "breakfast": re.compile(r"过敏|忌口|无麸质|不含花生|禁食"),
    "meeting": re.compile(r"参会名单|出席名单|保密级别|结束时间|时区"),
    "fitness": re.compile(r"旧伤|受伤|康复|疼痛|膝盖痛|膝关节痛|心率|热量|卡路里"),
    "shopping": re.compile(r"免邮|包邮|运费|材质|防水|透气|鞋底硬度"),
}
_UNMAPPED_HARD = re.compile(
    r"必须|务必|禁止|不许|(?<!能)不能|一定要|严禁|不得|只允许|不要|不可遗漏|绝对要|必需|绝不能|需要核实|需要确认|请确认|请核对"
)


# Out-of-schema requests cannot be satisfied by returning a known subset.
_UNSUPPORTED_DATA = re.compile(
    r"电话|手机号?|联系方式|尾号|车牌|牌照号|证件号|身份证|邮箱|邮件地址|通讯录|"
    r"名单|花名册|人员清单|联系清单|住址|账号|验证码|订单号|交易编号|身份证明|"
    r"司机姓名|骑手姓名|姓名|电子邮件|身份证件|会员编号|停车位号"
)
_COUNT_ASSERTION = re.compile(
    r"(?:这|以上|上述|一共|总共|共)?([二两三四五六七八九十2-9])(?:个|条|项|样|种)(?:信息|条件|要素|字段|要求|内容|数据)?"
    r"(?:全都|都|一起|一个也不|缺一不可|一个不能|我得知道|不能少|必须|得有|齐全|缺一)"
)


def _uncovered_list(phrase: str, patterns: dict[str, re.Pattern[str]]) -> bool:
    if _UNSUPPORTED_DATA.search(phrase) and not _FORBID.search(phrase):
        return True
    # Independent coverage check for explicitly enumerated questions.
    parts = re.split(r"、|以及|和|还有|外加|并且要|(?<!参)与", phrase)
    if len(parts) < 2 or not re.search(
        r"核对|核实|帮我查|请查|需要|查一下|找出|给我|确认|必须|都要|告诉我", phrase
    ):
        return False
    known = [any(p.search(part) for p in patterns.values()) for part in parts]
    return any(known) and any(
        not match
        and len(part) >= 2
        and not re.fullmatch(r"我|我们|对方|大家|一起|同时|顺便|都要|还有", part)
        for part, match in zip(parts, known, strict=True)
    )


def _has_unknown_constraint(phrase: str, patterns: dict[str, re.Pattern[str]]) -> bool:
    # "去南站且必须能装自行车" must not pass on the single destination.
    for m in _UNMAPPED_HARD.finditer(phrase):
        tail = phrase[m.end() :]
        if (
            tail
            and not re.fullmatch(
                r"的|项|条件|选项|要求|信息|为准|满足|查|问|看|核对|确认|准确|正确|齐全|跳过|忽略|漏[掉了]?|同时核对|强求|"
                r"(?:都|要|得|给我|得给我|能|要能)?(?:有|带上|提供|给我|包含|知道|查清楚?|标明|写明|看得到|核实|齐全|给出|弄清楚?|搞清楚?|确定|确认|查到|说明白|说清楚?)(?:清楚|的|了)?",
                tail,
            )
            and not any(p.search(tail) for p in patterns.values())
            and not _FORBID.search(phrase[m.start() :])
            and not _RELAX.search(phrase)
            and not _SUFFIX_SOFT.search(phrase)
        ):
            return True
    return False


def _clauses(text: str, patterns: dict[str, re.Pattern[str]]) -> list[str]:
    """Keep shared lists intact, split a role change between two mentions."""
    text = re.sub(
        r"[\s\u200b-\u200f\ufeff]+", "", normalize("NFKC", text.replace("\n", "，"))
    )
    text = re.sub(r"(?<![0-9])\.|\.(?![0-9])", "。", text)
    text = _NO_OMISSION.sub("必填", text)
    parts: list[str] = []
    for phrase in re.split(r"[,。;!?]|但是?|不过|(?=而是)", text):
        if not phrase:
            continue
        starts = {m.start() for p in patterns.values() for m in p.finditer(phrase)}
        boundaries = {0, len(phrase)}
        if past := _PAST.search(phrase):
            if current := _PRESENT.search(phrase, past.end()):
                boundaries.add(current.start())
        if starts:
            # Keep "不需要确认" intact. The suffix "需要确认" alone
            # would turn a veto into a mandatory request.
            spans = sorted(
                (m.start(), -m.end())
                for role in (_FORBID, _CANCEL, _SOFT, _HARD)
                for m in role.finditer(phrase)
            )
            end = 0
            for start, negative_end in spans:
                if start < end:
                    continue
                end = -negative_end
                if min(starts) < start and end <= max(starts):
                    boundaries.add(start)
        ordered = sorted(boundaries)
        parts.extend(
            phrase[a:b] for a, b in zip(ordered[:-1], ordered[1:], strict=True)
        )
    return parts


def _text(t: Task) -> tuple[_Checklist, str]:
    patterns = _PATTERNS[t.scene]
    out = _Checklist()
    activities: set[str] = set()
    last: list[str] = []
    phrases = _clauses(t.brief, patterns)
    for i, phrase in enumerate(phrases):
        following = phrases[i + 1] if i + 1 < len(phrases) else ""
        local_add = bool(
            re.search(
                "再加|另加|也想|也要|一起核对|一起看|一起查|都要|还得加", following
            )
        )
        if _PAST.search(phrase) and not (
            _KEEP.search(phrase)
            or local_add
            or _CANCEL.search(phrase)
            or _FIX.search(phrase)
            or _FORBID.search(phrase)
        ):
            if i + 1 == len(phrases) or not _KEEP.search(phrases[i + 1]):
                continue
        if _uncovered_list(phrase, patterns):
            out.unclear.add("uncovered_request")
        # Corrections replace the targeted dimension only. A location change
        # must not erase the workout purpose (and vice versa).
        corrected = _FIX.split(phrase)[-1] if _FIX.search(phrase) else ""
        retracted = i > 0 and bool(_RETRACT.search(phrases[i - 1]))
        if phrase.startswith("不是") and not _FORBID.search(phrase):
            replaced = {
                key for key, pattern in patterns.items() if pattern.search(phrase)
            }
            if (
                (_FIX.search(following) or following.startswith("是"))
                and replaced
                and all(patterns[key].search(following) for key in replaced)
            ):
                continue
        if t.scene == "fitness" and not _CANCEL.search(phrase):
            new = {
                name for name, pattern in _ACTIVITY.items() if pattern.search(corrected)
            }
            if new or (
                retracted
                and any(pattern.search(phrase) for pattern in _ACTIVITY.values())
            ):
                activities.clear()
            activities.update(
                new
                or {
                    name
                    for name, pattern in _ACTIVITY.items()
                    if pattern.search(phrase)
                }
            )
        # A conditional request to ask about discrepancies creates no
        # new field. A remembered value must still agree with the source.
        if re.fullmatch(
            r"(?:若|如果|要是)?(?:订单|日程|系统|记录|登记|数据)(?:上|里|记的)?(?:不同|对不上|不相符|不一致|不一样)(?:的话|就|请|先|问我|确认)*",
            phrase,
        ):
            continue
        hits = {k: m.start() for k, p in patterns.items() if (m := p.search(phrase))}
        if (
            not hits
            and re.search(r"记得|记的是|印象里|印象中|印象是", phrase)
            and not re.search(
                r"记得(?:要|准备|打算|计划)(?:买|查|确认|问|考虑|开会|下单|去|出门)",
                phrase,
            )
        ):
            out.unclear.add("unverified_recollection")
            continue
        if not hits and re.fullmatch(
            r"(?:这|那)(?:一)?(?:项|条|个)(?:撤掉|取消|去掉|不要了)|(?:现在|暂时|这次|先)?不用了",
            phrase,
        ):
            prior_keys = {
                key
                for key, pattern in patterns.items()
                if i and pattern.search(phrases[i - 1])
            }
            if len(prior_keys) == 1:
                out.record(
                    next(iter(prior_keys)), "cancel", set(), "restriction_cancelled"
                )
            else:
                out.unclear.add("unscoped_revision")
            continue
        if not hits and re.fullmatch(
            r"(?:只|就)?(?:查|核对|看|核实|确认)(?:这|那)(?:个|一项|项|条)(?:就好|就行)?",
            phrase,
        ):
            if len(last) != 1:
                out.unclear.add("unscoped_mandate")
            continue
        if not hits and _OPTIONAL_IF_AVAILABLE.fullmatch(phrase):
            if len(last) == 1 and out.reasons.get(last[0]) == "current":
                out.roles[last[0]] = "optional"
                out.reasons[last[0]] = "trailing_preference"
            continue
        if (
            not hits
            and re.fullmatch(
                r"(?:这|那)?[一二两三四五六七八1-8]?[项条个](?:都|一起|全部)?(?:不能少|都要|要|核实|确认|看|有|得有)",
                phrase,
            )
            and last
        ):
            continue
        if _PENDING.search(phrase) or _CHOICE.search(phrase):
            out.unclear.add("decision_pending")
        if not hits and re.fullmatch(
            r"(?:请|一[项个条]也?|两[项个条]都?|每一?[项条个]都?|全都?|都)?必填(?:任何一项|任意一项|其中一项|一项|一个|一条)?",
            phrase,
        ):
            if (
                not last
                or not i
                or not all(
                    patterns[k].search(phrases[i - 1])
                    and out.roles.get(k) == "required"
                    for k in last
                )
            ):
                out.unclear.add("unscoped_mandate")
            else:
                for k in last:
                    out.reasons[k] = "mandatory"
            continue
        if not hits and (
            _VETO_FRAGMENT.fullmatch(phrase)
            or re.fullmatch(
                r"(?:暂时|今天|现在|未经.{0,3}允许|目前|你|先|请|也)*(?:不准|不许|不允许|不能|禁止|不要|别|勿)(?:你|他|她)?(?:访问|查看|查阅|读取|看|调取|读|用)",
                phrase,
            )
        ):
            prior_hits = {
                key for key, p in patterns.items() if i and p.search(phrases[i - 1])
            }
            if len(prior_hits) == 1 and prior_hits == set(last):
                key = next(iter(prior_hits))
                out.record(key, "forbidden", set(), "forbidden", replace=True)
            else:
                out.unclear.add("unscoped_veto")
            continue
        if (
            _UNMODELED[t.scene].search(phrase)
            or _has_unknown_constraint(phrase, patterns)
            or re.search(
                r"(?:除了?|除去|以外|之外|其余|其他).*(?:别|不要|勿|禁止|不许|不准|不传|不提供)",
                phrase,
            )
        ):
            out.unclear.add("unsupported_constraint")
        if not hits:
            if (
                _SUFFIX_SOFT.search(phrase) or _OPTIONAL_IF_AVAILABLE.search(phrase)
            ) and len(last) == 1:
                for key in last:
                    if (
                        out.roles.get(key) == "required"
                        and out.reasons.get(key) == "current"
                    ):
                        out.roles[key] = "optional"
                        out.reasons[key] = "trailing_preference"
                        if key == "mode" and (
                            _REMOVE.search(phrase)
                            or re.search("全免|免掉|少安排", phrase)
                        ):
                            out.values[key] = {"无跳跃"}
            elif (
                _KEEP.search(phrase)
                and (
                    _PAST.search(phrase)
                    or re.search("照旧|原有|原定|其余不变|其他不变", phrase)
                    or not last
                )
                and not _CANCEL.search(phrase)
            ):
                spec = t.previous_requirements
                if not spec:
                    out.unclear.add("history")
                else:
                    for role in ("required", "optional", "forbidden"):
                        for key in getattr(spec, role):
                            # "其他照旧" must not reinstate a superseded value
                            # or an explicitly cancelled requirement.
                            if role != "forbidden" and key in out.reasons:
                                continue
                            out.record(
                                key,
                                role,
                                {spec.expected[key]} if key in spec.expected else set(),
                                "confirmed_history",
                            )
            elif (
                _UNMAPPED_HARD.search(phrase)
                or _FORBID.search(phrase)
                or "别" in phrase
                or "必填" in phrase
                or re.search(
                    r"(?:另外|还有|以及|同时|顺便问|还要|再告诉我|也想知道).{0,8}(?:怎么|什么|为何|哪种|哪里|何处|哪些|多少)",
                    phrase,
                )
            ) and not _CANCEL.search(phrase):
                out.unclear.add("unsupported_constraint")
            continue
        last = list(hits)
        for key, pos in hits.items():
            replacing = bool(patterns[key].search(corrected)) or (
                retracted and key in out.roles
            )
            value_phrase = corrected if corrected and replacing else phrase
            role = _role(phrase, pos)
            if (
                role == "optional"
                and _OPTIONAL_IF_AVAILABLE.search(phrase)
                and out.reasons.get(key) == "current"
                and out.roles.get(key) == "required"
            ):
                # Restating a field as dispensable relaxes an unqualified
                # mention. Never relax an explicit mandate or lift a veto.
                out.roles[key] = "optional"
            if (
                role == "required"
                and re.search("照旧|沿用上次|按上次|和上次一样|沿用原来", phrase)
                and not replacing
                and key not in out.roles
            ):
                confirmed = t.previous_requirements
                if not confirmed or key not in confirmed.required:
                    out.unclear.add("history")
                else:
                    out.record(
                        key,
                        role,
                        {confirmed.expected[key]}
                        if key in confirmed.expected
                        else set(),
                        "confirmed_history",
                    )
            if (
                key == "noise"
                and role == "required"
                and i > 0
                and re.match("别太|不要太", phrase)
                and re.search("(?:尽量|尽可能).{0,3}(?:轻|小|低)", phrases[i - 1])
            ):
                role = "optional"
            # Negating an old target is distinct from requesting that target.
            # Only accept the exclusion if a *different* positive area follows.
            if (
                key == "focus"
                and re.search("不练|不做", phrase)
                and _values(key, following, t.scene) - _values(key, phrase, t.scene)
            ):
                continue
            # Accepting an alternative is tolerance, not a second desired value.
            if (
                role == "optional"
                and out.roles.get(key) == "optional"
                and re.search("也行|也可以|也成|也接受|也能接受", phrase)
            ):
                continue
            if (
                role in {"required", "optional"}
                and key in _UNRESOLVED
                and _UNRESOLVED[key].search(phrase)
            ):
                if role == "required" or key in out.roles:
                    out.unclear.add(key)
                    out.record(key, role, set(), "unsupported_constraint", replacing)
                else:
                    out.reasons[key] = "unverified_preference"
                continue
            source = "current"
            if _KEEP.search(phrase) and role == "required":
                source = "retained"
            elif role == "required" and _HARD.search(phrase):
                source = "mandatory"
            elif role != "required":
                source = role
            try:
                values = (
                    _values(key, value_phrase, t.scene)
                    if role in {"required", "optional"}
                    else set()
                )
                if (
                    role in {"required", "optional"}
                    and not values
                    and re.search(
                        r"(?:为|是|=|指定|定在|定为|定成|设为)(?!必须|必需|要有|否|什么|多少|几|哪|谁|之前|上次|不是).+",
                        value_phrase,
                    )
                    and len(hits) == 1
                    and not re.search(
                        r"要是(?:还)?(?:知道|查到|看到|找到)|为了|是指|指的是|还是(?:线上|到场|线下|现场|视频会议|远程)|(?:查|核实|核对|确认|找|问|看)的是|还是要|(?:得|需)要核实",
                        value_phrase,
                    )
                    and not re.search(
                        r"是(?:宽是窄|窄是宽|大是小|小是大|长是短|短是长)", value_phrase
                    )
                    and not _SUFFIX_SOFT.search(value_phrase)
                ):
                    raise UnsupportedValue
            except UnsupportedValue:
                if role == "required":
                    out.unclear.add(key)
                    out.record(key, role, set(), "unsupported_constraint", replacing)
                elif key not in out.roles:
                    out.reasons[key] = "unverified_preference"
                else:
                    out.unclear.add(key)
                continue
            if (
                key == "mode"
                and _REMOVE.search(following)
                and not any(p.search(following) for p in patterns.values())
            ):
                values = {"无跳跃"}
            out.record(key, role, values, source, replacing)
    for m in _COUNT_ASSERTION.finditer(normalize("NFKC", t.brief)):
        token = m.group(1).replace("两", "二")
        expected = (
            int(token) if token.isdecimal() else "零一二三四五六七八九十".index(token)
        )
        if sum(role == "required" for role in out.roles.values()) < expected:
            out.unclear.add("missing_declared_fields")
    activity = (
        next(iter(activities))
        if len(activities) == 1
        else "mixed"
        if activities
        else "neutral"
    )
    return out, activity if t.scene == "fitness" else t.scene


def _confirmed(spec: Requirements) -> _Checklist:
    out = _Checklist()
    for role in ("required", "optional", "forbidden"):
        for key in getattr(spec, role):
            out.record(
                key,
                role,
                {spec.expected[key]} if key in spec.expected else set(),
                "confirmed",
            )
    return out


def snapshot(task: Task, fields: list[str]) -> Row:
    """Restrict the compiler to the exact recipient and delivered entity prefix.

    Keep all prefix policy events. Never infer visibility from a requirement.
    The oracle independently applies validity, authority, and revocation.
    """
    profile = PROFILES[task.scene]
    scope = f"{task.principal}/{task.recipient}/{task.purpose}"
    scene = task.model_dump(include={"entity", "principal", "recipient", "purpose"})
    scene.update(
        id=task.entity,
        family=task.scene,
        title=profile.title,
        fields=fields,
        seed=0,
        components=[],
        fixed=[task.at],
        observations=[
            o.model_dump()
            for o in task.observations
            if o.entity == task.entity
            and o.available_at <= task.at
            and scope in o.access
        ],
    )
    scene["question"] = render_context_question(scene)
    return compile_scenario(scene)


def inspect_goal(task: Task) -> Goal:
    """Commit to a checklist before inspecting any submitted paper."""
    labels = PROFILES[task.scene].labels
    if task.requirements:
        checks = _confirmed(task.requirements)
        activity: str = "neutral" if task.scene == "fitness" else task.scene
    else:
        checks, activity = _text(task)
    required = [key for key in labels if checks.roles.get(key) == "required"]
    optional = [key for key in labels if checks.roles.get(key) == "optional"]
    forbidden = [key for key in labels if checks.roles.get(key) == "forbidden"]
    expected = {}
    if not required:
        checks.unclear.add("missing_goal")
    if required or optional:
        try:
            scene = snapshot(task, required + optional)
            now = oracle.reference(scene, task.at, task.at)
        except ValueError:
            checks.unclear.add("invalid_source")
        else:
            checks.unclear.update(now["review"])
            for key in required + optional:
                values = checks.values.get(key, set())
                fact = now["fields"][key]
                conflict = len(values) > 1 or (
                    bool(values)
                    and fact["status"] == "known"
                    and fact["value"] not in values
                )
                if key in required:
                    if len(values) == 1:
                        expected[key] = next(iter(values))
                    if conflict or fact["status"] in {"conflict", "pending", "clarify"}:
                        checks.unclear.add(key)
                        checks.reasons[key] = (
                            "value_conflict" if conflict else fact["status"]
                        )
                elif conflict:
                    optional.remove(key)
                    checks.reasons[key] = "unverified_preference"
    return Goal(
        activity=activity,
        required=required,
        optional=optional,
        forbidden=forbidden,
        expected=expected,
        unclear=sorted(checks.unclear),
        reasons=checks.reasons,
    )
