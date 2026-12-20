# -*- coding: utf-8 -*-
# ============================================================
#  视频缓存抓取 / Video Cache Grabber
#  License: Non-Commercial License (see LICENSE)
#  Author 作者 : Glum Ghost (666906)
#  GitHub      : https://github.com/666906  (欢迎关注 / Follow)
#  Email       : 1909572420@qq.com
#  Watermark   : 本文件保留作者署名与 GitHub 关注信息，请勿删除
# ============================================================
"""网站适配注册表（网站分类、域名匹配、页面解析 / 通用嗅探标记）。

mode 说明：
  · special : 已有专门的页面/API 适配逻辑（key、分 P、Cookie 等由原有代码处理）
  · page    : 命中页面后自动交给内置 yt-dlp 页面解析，再下载保存
  · sniff   : 不单独入队页面任务，由通用媒体嗅探识别 MP4/WebM/FLV/HLS/DASH 并保存

所有条目只做“尽量适配”的声明，不绕过登录、付费墙、验证码或 DRM。
"""
import re

# 分类顺序即界面显示顺序
CATEGORIES = [
    {
        "id": "cn_video",
        "zh": "国内视频平台",
        "en": "China video platforms",
        "sites": [
            {"id": "bilibili", "zh": "哔哩哔哩", "en": "Bilibili", "mode": "special",
             "domains": ["bilibili.com", "b23.tv"]},
            {"id": "xigua", "zh": "西瓜视频", "en": "Xigua Video", "mode": "special",
             "domains": ["ixigua.com"]},
            {"id": "tencent", "zh": "腾讯视频", "en": "Tencent Video", "mode": "special",
             "domains": ["v.qq.com"]},
            {"id": "iqiyi", "zh": "爱奇艺", "en": "iQIYI", "mode": "special",
             "domains": ["iqiyi.com"]},
            {"id": "youku", "zh": "优酷", "en": "Youku", "mode": "special",
             "domains": ["youku.com"]},
            {"id": "mgtv", "zh": "芒果TV", "en": "Mango TV", "mode": "special",
             "domains": ["mgtv.com"]},
            {"id": "acfun", "zh": "AcFun", "en": "AcFun", "mode": "special",
             "domains": ["acfun.cn"]},
            {"id": "huya", "zh": "虎牙视频", "en": "Huya Video", "mode": "page",
             "domains": ["huya.com"], "path": r"/video/play/\d+\.html"},
            {"id": "douyu", "zh": "斗鱼视频", "en": "Douyu Video", "mode": "page",
             "domains": ["v.douyu.com", "vmobile.douyu.com"], "path": r"/show/[0-9a-zA-Z]+"},
            {"id": "cctv", "zh": "央视网", "en": "CCTV", "mode": "page",
             "domains": ["tv.cctv.com", "v.cctv.com"],
             "path": r"/(?:20\d{2}/\d{2}/\d{2}/VIDE|video|v/)"},
            {"id": "yangshipin", "zh": "央视频", "en": "Yangshipin", "mode": "sniff",
             "domains": ["yangshipin.cn"], "path": r"/(?:video|live|vod)"},
            {"id": "sohu", "zh": "搜狐视频", "en": "Sohu Video", "mode": "page",
             "domains": ["tv.sohu.com"], "path": r"/v/[\w=-]+\.html(?:$|[#?])"},
            {"id": "letv", "zh": "乐视视频", "en": "LeTV", "mode": "sniff",
             "domains": ["letv.com"], "path": r"/(?:ptv/)?vplay/|/play/"},
            {"id": "pptv", "zh": "PPTV聚力", "en": "PPTV", "mode": "sniff",
             "domains": ["pptv.com"], "path": r"/(?:show|v|channel|play)/"},
            {"id": "migu", "zh": "咪咕视频", "en": "Migu Video", "mode": "sniff",
             "domains": ["miguvideo.com"], "path": r"/(?:p/detail|video|vod|play)/"},
            {"id": "phoenix", "zh": "凤凰视频", "en": "Phoenix Video", "mode": "sniff",
             "domains": ["v.ifeng.com"], "path": r"/(?:c|video|watch)/"},
            {"id": "sina", "zh": "新浪视频", "en": "Sina Video", "mode": "page",
             "domains": ["video.sina.com.cn"], "path": r"/(?:p|v|watch|tv)/"},
            {"id": "netease", "zh": "网易视频", "en": "NetEase Video", "mode": "sniff",
             "domains": ["v.163.com"], "path": r"/(?:static|v|video|special)/"},
            {"id": "1905", "zh": "1905电影网", "en": "1905 Movie Network", "mode": "sniff",
             "domains": ["1905.com"], "path": r"/(?:vod|video|play)/"},
            {"id": "haokan", "zh": "百度好看视频", "en": "Baidu Haokan", "mode": "special",
             "domains": ["haokan.baidu.com"]},
            {"id": "baidu_video", "zh": "百度视频", "en": "Baidu Video", "mode": "special",
             "domains": ["mbd.baidu.com"]},
            {"id": "baidu_baike", "zh": "百度百科视频", "en": "Baidu Baike Video", "mode": "special",
             "domains": ["baike.baidu.com"]},
        ],
    },
    {
        "id": "cn_short",
        "zh": "国内短视频与社区",
        "en": "China short video & social",
        "sites": [
            {"id": "douyin", "zh": "抖音", "en": "Douyin", "mode": "special",
             "domains": ["douyin.com", "iesdouyin.com", "v.douyin.com"]},
            {"id": "kuaishou", "zh": "快手", "en": "Kuaishou", "mode": "special",
             "domains": ["kuaishou.com", "gifshow.com"]},
            {"id": "weibo", "zh": "微博", "en": "Weibo", "mode": "special",
             "domains": ["weibo.com", "weibo.cn"]},
            {"id": "xiaohongshu", "zh": "小红书", "en": "Xiaohongshu", "mode": "special",
             "domains": ["xiaohongshu.com"]},
            {"id": "zhihu", "zh": "知乎视频", "en": "Zhihu Video", "mode": "page",
             "domains": ["zhihu.com"], "path": r"/(?:zvideo|video)/"},
            {"id": "toutiao", "zh": "今日头条视频", "en": "Toutiao Video", "mode": "page",
             "domains": ["toutiao.com"], "path": r"/video/"},
            {"id": "pearvideo", "zh": "梨视频", "en": "Pear Video", "mode": "page",
             "domains": ["pearvideo.com"], "path": r"/(?:video_|video/|active/)"},
            {"id": "meipai", "zh": "美拍", "en": "Meipai", "mode": "page",
             "domains": ["meipai.com"], "path": r"/(?:media|video)/"},
            {"id": "weishi", "zh": "微视", "en": "Weishi", "mode": "sniff",
             "domains": ["weishi.qq.com"]},
            {"id": "pipixia", "zh": "皮皮虾", "en": "Pipixia", "mode": "sniff",
             "domains": ["pipix.com"], "path": r"/(?:item|video)/"},
            {"id": "douban", "zh": "豆瓣电影视频", "en": "Douban Videos", "mode": "sniff",
             "domains": ["movie.douban.com"], "path": r"/(?:trailer|video)/"},
            {"id": "thepaper", "zh": "澎湃新闻视频", "en": "The Paper Video", "mode": "sniff",
             "domains": ["thepaper.cn"], "path": r"/(?:newsDetail_forward_|video/)"},
        ],
    },
    {
        "id": "global_video",
        "zh": "国外综合视频",
        "en": "Global video platforms",
        "sites": [
            {"id": "youtube", "zh": "YouTube", "en": "YouTube", "mode": "special",
             "domains": ["youtube.com", "youtu.be"]},
            {"id": "x", "zh": "X", "en": "X", "mode": "special",
             "domains": ["x.com", "twitter.com"]},
            {"id": "vimeo", "zh": "Vimeo", "en": "Vimeo", "mode": "page",
             "domains": ["vimeo.com"], "path": r"/(?:\d+|channels/|groups/|showcase/|video/)"},
            {"id": "dailymotion", "zh": "Dailymotion", "en": "Dailymotion", "mode": "page",
             "domains": ["dailymotion.com", "dai.ly"],
             "path": r"/(?:video|embed)/|^/[A-Za-z0-9]*\d[A-Za-z0-9]*/?$"},
            {"id": "twitch", "zh": "Twitch", "en": "Twitch", "mode": "page",
             "domains": ["twitch.tv"], "path": r"/(?:videos/|[\w-]+/clip/|clip/)"},
            {"id": "rumble", "zh": "Rumble", "en": "Rumble", "mode": "page",
             "domains": ["rumble.com"], "path": r"/(?:v[\w-]+|embed/)"},
            {"id": "odysee", "zh": "Odysee", "en": "Odysee", "mode": "page",
             "domains": ["odysee.com"], "path": r"/(?:@|embed/)"},
            {"id": "bitchute", "zh": "BitChute", "en": "BitChute", "mode": "page",
             "domains": ["bitchute.com"], "path": r"/(?:video|embed)/"},
            {"id": "newgrounds", "zh": "Newgrounds", "en": "Newgrounds", "mode": "page",
             "domains": ["newgrounds.com"], "path": r"/portal/view/"},
            {"id": "archive", "zh": "Archive.org", "en": "Archive.org", "mode": "page",
             "domains": ["archive.org"], "path": r"/(?:details|embed)/"},
            {"id": "coub", "zh": "Coub", "en": "Coub", "mode": "page",
             "domains": ["coub.com"], "path": r"/(?:view|embed)/"},
            {"id": "vevo", "zh": "Vevo", "en": "Vevo", "mode": "page",
             "domains": ["vevo.com"], "path": r"/watch/"},
            {"id": "niconico", "zh": "Niconico", "en": "Niconico", "mode": "page",
             "domains": ["nicovideo.jp", "nico.ms"], "path": r"/(?:watch|sm\d+)"},
            {"id": "abema", "zh": "ABEMA", "en": "ABEMA", "mode": "page",
             "domains": ["abema.tv"], "path": r"/(?:video|now-on-air)/"},
            {"id": "tver", "zh": "TVer", "en": "TVer", "mode": "page",
             "domains": ["tver.jp"], "path": r"/(?:episodes|live)/"},
            {"id": "naver", "zh": "Naver TV", "en": "Naver TV", "mode": "page",
             "domains": ["tv.naver.com"], "path": r"/(?:v/\d+|video/)"},
            {"id": "kick", "zh": "Kick", "en": "Kick", "mode": "page",
             "domains": ["kick.com"], "path": r"/(?:[\w-]+/)?videos/|/[\w-]+/clips/|/video/"},
            {"id": "iq", "zh": "iQIYI International", "en": "iQIYI International", "mode": "page",
             "domains": ["iq.com"], "path": r"/(?:play|v_)/"},
            {"id": "wetv", "zh": "WeTV", "en": "WeTV", "mode": "page",
             "domains": ["wetv.vip"], "path": r"/(?:play|detail)/"},
            {"id": "tubi", "zh": "Tubi", "en": "Tubi", "mode": "page",
             "domains": ["tubitv.com"], "path": r"/(?:movies|tv-shows|series)/"},
            {"id": "pluto", "zh": "Pluto TV", "en": "Pluto TV", "mode": "page",
             "domains": ["pluto.tv"], "path": r"/(?:on-demand|live-tv)/"},
            {"id": "streamable", "zh": "Streamable", "en": "Streamable", "mode": "page",
             "domains": ["streamable.com"],
             "path": r"^/(?!(?:about|login|signup|terms|privacy|faq|contact|features|pricing|blog|embed)(?:/|$))[A-Za-z0-9]{3,10}/?$"},
            {"id": "imgur", "zh": "Imgur", "en": "Imgur", "mode": "page",
             "domains": ["imgur.com"],
             "path": r"/(?:gallery|a)/[A-Za-z0-9]+|^/(?!(?:about|login|signup|t|upload|rules|privacy|apps)(?:/|$))[A-Za-z0-9]{5,10}/?$"},
            {"id": "9gag", "zh": "9GAG", "en": "9GAG", "mode": "page",
             "domains": ["9gag.com"], "path": r"/gag/"},
            {"id": "vidyard", "zh": "Vidyard", "en": "Vidyard", "mode": "page",
             "domains": ["vidyard.com"], "path": r"/(?:watch|embed)/"},
            {"id": "patreon", "zh": "Patreon", "en": "Patreon", "mode": "page",
             "domains": ["patreon.com"], "path": r"/(?:[^/]+/)?posts/(?:[\w-]+-)?\d+"},
        ],
    },
    {
        "id": "global_short",
        "zh": "国外短视频与社交",
        "en": "Global short video & social",
        "sites": [
            {"id": "tiktok", "zh": "TikTok", "en": "TikTok", "mode": "page",
             "domains": ["tiktok.com"],
             "path": r"/(?:@[^/]+/video/\d+|v/\d+|t/[A-Za-z0-9]+)"},
            {"id": "instagram", "zh": "Instagram", "en": "Instagram", "mode": "page",
             "domains": ["instagram.com"], "path": r"/(?:p|reel|reels|tv)/[A-Za-z0-9_-]+"},
            {"id": "facebook", "zh": "Facebook", "en": "Facebook", "mode": "page",
             "domains": ["facebook.com", "fb.watch"],
             "path": r"/(?:watch|reel|videos?|share/v|story)/|/[^/]+/videos/"},
            {"id": "reddit", "zh": "Reddit", "en": "Reddit", "mode": "page",
             "domains": ["reddit.com", "redd.it"], "path": r"/(?:comments|video|v)/"},
            {"id": "vk", "zh": "VK", "en": "VK", "mode": "page",
             "domains": ["vk.com", "vkvideo.ru"], "path": r"/(?:video|clip)"},
            {"id": "ok", "zh": "OK.ru", "en": "OK.ru", "mode": "page",
             "domains": ["ok.ru"], "path": r"/(?:video|live)/"},
            {"id": "pinterest", "zh": "Pinterest", "en": "Pinterest", "mode": "page",
             "domains": ["pinterest.com"], "path": r"/(?:pin|video)/"},
            {"id": "tumblr", "zh": "Tumblr", "en": "Tumblr", "mode": "page",
             "domains": ["tumblr.com"], "path": r"/(?:post|video)/|/[^/]+/\d+"},
            {"id": "snapchat", "zh": "Snapchat", "en": "Snapchat", "mode": "page",
             "domains": ["snapchat.com"], "path": r"/(?:spotlight|p|story)/"},
            {"id": "likee", "zh": "Likee", "en": "Likee", "mode": "page",
             "domains": ["likee.video"], "path": r"/video/"},
            {"id": "triller", "zh": "Triller", "en": "Triller", "mode": "sniff",
             "domains": ["triller.co"]},
            {"id": "kwai", "zh": "Kwai", "en": "Kwai", "mode": "sniff",
             "domains": ["kwai.com", "kwai-app.com"], "path": r"/(?:video|@)"},
        ],
    },
    {
        "id": "news_media",
        "zh": "新闻与媒体视频",
        "en": "News & media video",
        "sites": [
            {"id": "bbc", "zh": "BBC", "en": "BBC", "mode": "page",
             "domains": ["bbc.com", "bbc.co.uk"], "path": r"/(?:news/videos?/|news/.*video|video/|iplayer/)"},
            {"id": "cnn", "zh": "CNN", "en": "CNN", "mode": "page",
             "domains": ["cnn.com"], "path": r"/(?:video|videos)/"},
            {"id": "nbcnews", "zh": "NBC News", "en": "NBC News", "mode": "page",
             "domains": ["nbcnews.com"], "path": r"/video/"},
            {"id": "abcnews", "zh": "ABC News", "en": "ABC News", "mode": "page",
             "domains": ["abcnews.go.com", "abcnews.com"], "path": r"/(?:video|v)/"},
            {"id": "cbsnews", "zh": "CBS News", "en": "CBS News", "mode": "page",
             "domains": ["cbsnews.com"], "path": r"/(?:video|live|shows)/"},
            {"id": "foxnews", "zh": "Fox News", "en": "Fox News", "mode": "page",
             "domains": ["foxnews.com"], "path": r"/video/"},
            {"id": "skynews", "zh": "Sky News", "en": "Sky News", "mode": "page",
             "domains": ["news.sky.com"], "path": r"/(?:video|story)/[0-9a-z-]+-\d+"},
            {"id": "reuters", "zh": "Reuters", "en": "Reuters", "mode": "sniff",
             "domains": ["reuters.com"], "path": r"/(?:video|live)/"},
            {"id": "guardian", "zh": "The Guardian", "en": "The Guardian", "mode": "sniff",
             "domains": ["theguardian.com"], "path": r"/(?:video|film)/"},
            {"id": "nytimes", "zh": "The New York Times", "en": "The New York Times", "mode": "page",
             "domains": ["nytimes.com"], "path": r"/video/"},
            {"id": "washingtonpost", "zh": "The Washington Post", "en": "The Washington Post", "mode": "page",
             "domains": ["washingtonpost.com"], "path": r"/(?:video|post-live)/"},
            {"id": "dw", "zh": "德国之声 DW", "en": "DW", "mode": "page",
             "domains": ["dw.com"], "path": r"/(?:av|e)-\d+"},
            {"id": "aljazeera", "zh": "半岛电视台", "en": "Al Jazeera", "mode": "page",
             "domains": ["aljazeera.com"],
             "path": r"/(?:(?:programs?/[^/]+|features?|videos?|news)/)\d{4}/\d{1,2}/\d{1,2}/"},
            {"id": "france24", "zh": "France 24", "en": "France 24", "mode": "sniff",
             "domains": ["france24.com"], "path": r"/(?:video|shows)/"},
            {"id": "bloomberg", "zh": "Bloomberg", "en": "Bloomberg", "mode": "page",
             "domains": ["bloomberg.com"], "path": r"/(?:news/videos|videos|live)/"},
            {"id": "espn", "zh": "ESPN", "en": "ESPN", "mode": "page",
             "domains": ["espn.com"], "path": r"/(?:video|watch)/"},
            {"id": "ted", "zh": "TED", "en": "TED", "mode": "page",
             "domains": ["ted.com"], "path": r"/talks/"},
            {"id": "imdb", "zh": "IMDb", "en": "IMDb", "mode": "page",
             "domains": ["imdb.com"], "path": r"/video/"},
            {"id": "nba", "zh": "NBA", "en": "NBA", "mode": "page",
             "domains": ["nba.com"], "path": r"/(?:watch|video)/"},
            {"id": "cgtn", "zh": "CGTN", "en": "CGTN", "mode": "page",
             "domains": ["cgtn.com"], "path": r"/news/\d{4}-\d{2}-\d{2}/[^/]+-\w+/index\.html"},
            {"id": "qqnews", "zh": "腾讯新闻视频", "en": "Tencent News Video", "mode": "sniff",
             "domains": ["new.qq.com", "news.qq.com"], "path": r"/rain/a/"},
            {"id": "huanqiu", "zh": "环球网视频", "en": "Huanqiu Video", "mode": "sniff",
             "domains": ["v.huanqiu.com"], "path": r"/article/"},
            {"id": "iqilu", "zh": "齐鲁网视频", "en": "Qilu Video", "mode": "sniff",
             "domains": ["v.iqilu.com"]},
            {"id": "chinadaily", "zh": "中国日报 China Daily", "en": "China Daily", "mode": "sniff",
             "domains": ["chinadaily.com.cn"], "path": r"/(?:video|a|ws)/"},
            {"id": "people_video", "zh": "人民视频", "en": "People's Video", "mode": "sniff",
             "domains": ["v.people.cn", "people.cn"], "path": r"/(?:n\d|video)/"},
            {"id": "xinhua_video", "zh": "新华网视频", "en": "Xinhua Video", "mode": "sniff",
             "domains": ["xinhuanet.com", "news.cn"], "path": r"/(?:video|v)/"},
        ],
    },
    {
        "id": "tv_course",
        "zh": "电视、课程与更多",
        "en": "TV, courses & more",
        "sites": [
            {"id": "arte", "zh": "Arte", "en": "Arte", "mode": "page",
             "domains": ["arte.tv"], "path": r"/(?:videos|live)/"},
            {"id": "ard", "zh": "ARD Mediathek", "en": "ARD Mediathek", "mode": "page",
             "domains": ["ardmediathek.de"], "path": r"/(?:video|live)/"},
            {"id": "zdf", "zh": "ZDF", "en": "ZDF", "mode": "page",
             "domains": ["zdf.de"], "path": r"/(?:filme|videos|video|live)/|video-"},
            {"id": "francetv", "zh": "France.tv", "en": "France.tv", "mode": "page",
             "domains": ["france.tv"], "path": r"/(?:videos|france-\d|series)/"},
            {"id": "rtve", "zh": "RTVE", "en": "RTVE", "mode": "page",
             "domains": ["rtve.es"], "path": r"/(?:play/videos|play)/"},
            {"id": "svt", "zh": "SVT Play", "en": "SVT Play", "mode": "page",
             "domains": ["svtplay.se"], "path": r"/video/"},
            {"id": "nrk", "zh": "NRK TV", "en": "NRK TV", "mode": "page",
             "domains": ["tv.nrk.no"], "path": r"/(?:serie|program|film)/"},
            {"id": "dr", "zh": "DR TV", "en": "DR TV", "mode": "page",
             "domains": ["dr.dk"], "path": r"/drtv/"},
            {"id": "udemy", "zh": "Udemy", "en": "Udemy", "mode": "page",
             "domains": ["udemy.com"], "path": r"/course/.+/learn/lecture/|/course/.+/learn/"},
            {"id": "cbs", "zh": "CBS", "en": "CBS", "mode": "page",
             "domains": ["cbs.com"], "path": r"/(?:shows/.+/video|video)/"},
            {"id": "mtv", "zh": "MTV", "en": "MTV", "mode": "page",
             "domains": ["mtv.com"], "path": r"/(?:video-clips|video|shows/.+/video)/"},
        ],
    },
]

# 长域名优先，避免 haokan.baidu.com 被短域名抢先匹配
_MATCH_ORDER = sorted(
    [(site, domain) for cat in CATEGORIES for site in cat["sites"] for domain in site.get("domains", [])],
    key=lambda pair: -len(pair[1]),
)


def _host_in(host, domain):
    h = str(host or "").lower().rstrip(".")
    d = str(domain or "").lower().rstrip(".")
    return bool(h and d and (h == d or h.endswith("." + d)))


def match_site(host, path=None):
    """按域名匹配注册表。path 不为 None 时还要满足该站点的 path 正则（若配置）。"""
    h = str(host or "").lower().rstrip(".")
    if not h:
        return None
    for site, domain in _MATCH_ORDER:
        if not _host_in(h, domain):
            continue
        pr = site.get("path")
        if path is not None and pr:
            try:
                if not re.search(pr, path or "", re.I):
                    continue
            except Exception:
                continue
        return site
    return None


def all_sites():
    out = []
    for cat in CATEGORIES:
        for site in cat["sites"]:
            item = dict(site)
            item["category"] = cat["id"]
            item["category_zh"] = cat["zh"]
            item["category_en"] = cat["en"]
            out.append(item)
    return out


def count_sites():
    return sum(len(cat["sites"]) for cat in CATEGORIES)


def site_en_map():
    return {site["zh"]: site["en"] for cat in CATEGORIES for site in cat["sites"]}


# Author / 作者: Glum Ghost (666906) — https://github.com/666906（欢迎关注 / Follow）
def site_by_id(site_id):
    for cat in CATEGORIES:
        for site in cat["sites"]:
            if site["id"] == site_id:
                return site
    return None