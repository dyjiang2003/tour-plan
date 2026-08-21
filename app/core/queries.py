"""根据旅行需求生成搜索查询:按目的地×主题,含自媒体/票务平台的 site: 定向。"""
from app.models.request import TravelRequest

# 通过搜索引擎定向检索各平台公开内容(不直接爬站内,避免反爬/登录态问题)
# 以下站点均已实测:DDG 定向搜索 + fetch_page_text 抓正文 >300 字
_MEDIA_SITES = [
    "xiaohongshu.com",
    "mafengwo.cn",
    "zhihu.com",
    "smzdm.com",  # 什么值得买:移动版文章可抓,部分 post 页正文为空
    "sohu.com",
    "163.com",
]
_TICKET_SITES = ["ctrip.com", "qunar.com"]
_FORUM_SITES = ["qyer.com", "douban.com"]  # 穷游/豆瓣小组:已实测公开可抓
_GUIDE_SITES = ["jingyan.baidu.com"]  # 百度经验:图文攻略,实测可抓
# 户外/旅行社区:8264、磨房、游侠客,实测可抓
_OUTDOOR_SITES = ["8264.com", "doyouhike.net", "youxiake.com"]

_MAX_QUERIES = 40  # 控制总查询数,避免触发搜索限流


def build_queries(req: TravelRequest) -> list[str]:
    queries: list[str] = []

    # 大交通:出发地 → 首目的地 → 城市间 → 返回地
    # 交通查询放在最前,避免多目的地时被 _MAX_QUERIES 截断
    queries.append(f"{req.departure} 到 {req.destinations[0]} 高铁 机票 价格")
    for a, b in zip(req.destinations, req.destinations[1:]):
        queries.append(f"{a} 到 {b} 交通 怎么走")
    queries.append(f"{req.destinations[-1]} 到 {req.return_to} 高铁 机票 价格")

    for dest in req.destinations:
        queries += [
            f"{dest} 旅游攻略 {req.days}天 行程",
            f"{dest} 景点 门票 价格 预约",
            f"{dest} 住宿推荐 住哪里方便",
            f"{dest} 酒店 推荐 价格",
            f"{dest} 美食 必吃",
            f"{dest} 旅游 避坑 注意事项",
            f"{dest} 最佳旅游季节 天气",
        ]
        queries += [f"{dest} 旅游攻略 site:{s}" for s in _MEDIA_SITES]
        queries += [f"{dest} 门票 site:{s}" for s in _TICKET_SITES]
        queries += [f"{dest} 旅游攻略 site:{s}" for s in _FORUM_SITES]
        queries += [f"{dest} 旅游攻略 site:{s}" for s in _GUIDE_SITES]
        # 户外社区放最后,多目的地被 _MAX_QUERIES 截断时优先保住前面的通用查询
        queries += [f"{dest} 游记 攻略 site:{s}" for s in _OUTDOOR_SITES]

    if req.preferences:
        queries.append(f"{' '.join(req.destinations)} {req.preferences} 攻略")

    # 去重并保持顺序,再截断
    return list(dict.fromkeys(queries))[:_MAX_QUERIES]


def build_platform_queries(req: TravelRequest) -> list[str]:
    """平台插件用的短关键词查询(不带 site:,数量从简,控制平台请求量)。"""
    queries = [f"{d} 旅游攻略" for d in req.destinations]
    if req.preferences:
        queries.append(f"{' '.join(req.destinations)} {req.preferences}")
    return queries
