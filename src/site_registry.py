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
import copy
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
             "domains": ["huya.com"], "path": r"/video/play/\d+\.html|^/(?:room/)?\d{3,}/?$"},
            {"id": "douyu", "zh": "斗鱼视频", "en": "Douyu Video", "mode": "page",
             "domains": ["douyu.com", "v.douyu.com", "vmobile.douyu.com"],
             "path": r"/show/[0-9a-zA-Z]+|^/(?:room/)?\d{2,}/?$"},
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
             "domains": ["miguvideo.com"], "path": r"/(?:p/detail|video|vod|play|live|channel|match)"},
            {"id": "phoenix", "zh": "凤凰视频", "en": "Phoenix Video", "mode": "sniff",
             "domains": ["v.ifeng.com"], "path": r"/(?:c|video|watch)/"},
            {"id": "sina", "zh": "新浪视频", "en": "Sina Video", "mode": "page",
             "domains": ["video.sina.com.cn"], "path": r"/(?:p|v|watch|tv)/"},
            {"id": "netease", "zh": "网易视频", "en": "NetEase Video", "mode": "sniff",
             "domains": ["v.163.com", "music.163.com", "cc.163.com"]},
            {"id": "1905", "zh": "1905电影网", "en": "1905 Movie Network", "mode": "sniff",
             "domains": ["1905.com"], "path": r"/(?:vod|video|play)/"},
            {"id": "haokan", "zh": "百度好看视频", "en": "Baidu Haokan", "mode": "special",
             "domains": ["haokan.baidu.com"]},
            {"id": "baidu_video", "zh": "百度视频", "en": "Baidu Video", "mode": "special",
             "domains": ["mbd.baidu.com"]},
            {"id": "baidu_baike", "zh": "百度百科视频", "en": "Baidu Baike Video", "mode": "special",
             "domains": ["baike.baidu.com"]},
            {"id": "yy", "zh": "YY直播", "en": "YY Live", "mode": "page",
             "domains": ["yy.com"], "path": r"^/[A-Za-z0-9_]+/?$"},
            {"id": "baidu_live", "zh": "百度直播", "en": "Baidu Live", "mode": "page",
             "domains": ["live.baidu.com"]},
            {"id": "looklive", "zh": "网易Look直播", "en": "NetEase Look Live", "mode": "page",
             "domains": ["look.163.com"]},
            {"id": "geekbang", "zh": "极客时间", "en": "Geekbang", "mode": "page",
             "domains": ["time.geekbang.org"], "path": r"/course/detail/"},
            {"id": "hupu", "zh": "虎扑", "en": "Hupu", "mode": "page",
             "domains": ["hupu.com"], "path": r"/\d+\.html|/video"},
            {"id": "tangdou", "zh": "糖豆广场舞", "en": "Tangdou", "mode": "page",
             "domains": ["tangdou.com"]},
            {"id": "miaopai", "zh": "秒拍", "en": "Miaopai", "mode": "page",
             "domains": ["miaopai.com"], "path": r"/media/|/show"},
            {"id": "xinpianchang", "zh": "新片场", "en": "Xinpianchang", "mode": "page",
             "domains": ["xinpianchang.com"]},
            {"id": "ximalaya", "zh": "喜马拉雅", "en": "Ximalaya", "mode": "page",
             "domains": ["ximalaya.com"], "path": r"/sound/"},
            {"id": "yinyuetai", "zh": "音悦台", "en": "YinYueTai", "mode": "page",
             "domains": ["yinyuetai.com"], "path": r"/video/|video\.html"},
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
             "domains": ["xiaohongshu.com", "xhslink.com"]},
            {"id": "zhihu", "zh": "知乎视频", "en": "Zhihu Video", "mode": "page",
             "domains": ["zhihu.com"], "path": r"/(?:zvideo|video|theater|people|live)"},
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
            {"id": "blued", "zh": "Blued直播", "en": "Blued Live", "mode": "page",
             "domains": ["blued.cn"], "path": r"/live"},
            {"id": "qiandurebo", "zh": "千度热播", "en": "Qiandurebo", "mode": "page",
             "domains": ["qiandurebo.com"]},
            {"id": "maoerfm", "zh": "猫耳FM直播", "en": "MaoerFM Live", "mode": "page",
             "domains": ["missevan.com", "missevan.cn"], "path": r"/live/"},
            {"id": "kugou", "zh": "酷狗直播", "en": "Kugou Live", "mode": "page",
             "domains": ["kugou.com"]},
            {"id": "huajiao", "zh": "花椒直播", "en": "Huajiao", "mode": "page",
             "domains": ["huajiao.com"]},
            {"id": "liuxing", "zh": "流星直播", "en": "Liuxing", "mode": "page",
             "domains": ["7u66.com"]},
            {"id": "changliao", "zh": "畅聊直播", "en": "Changliao", "mode": "page",
             "domains": ["tlclw.com"]},
            {"id": "yingke", "zh": "映客直播", "en": "Inke Live", "mode": "page",
             "domains": ["inke.cn"]},
            {"id": "yinbo", "zh": "音播直播", "en": "Yinbo", "mode": "page",
             "domains": ["ybw1666.com"]},
            {"id": "haixiu", "zh": "嗨秀/乐嗨直播", "en": "Haixiu/Lehai", "mode": "page",
             "domains": ["haixiutv.com", "lehaitv.com"]},
            {"id": "vvxqiu", "zh": "VV星球", "en": "VVXQIU", "mode": "page",
             "domains": ["vvxqiu.com", "wasaixiu.com"]},
            {"id": "pplive", "zh": "漂漂/花猫直播", "en": "PPLive/Huamao", "mode": "page",
             "domains": ["weimipopo.com", "catshow168.com"]},
            {"id": "sixroom", "zh": "六间房直播", "en": "6Room Live", "mode": "page",
             "domains": ["6.cn", "6rooms.com"]},
            {"id": "taobao", "zh": "淘宝直播", "en": "Taobao Live", "mode": "page",
             "domains": ["tb.cn", "live.taobao.com", "huodong.m.taobao.com"]},
            {"id": "jd", "zh": "京东直播", "en": "JD Live", "mode": "page",
             "domains": ["3.cn", "lives.jd.com"]},
            {"id": "lianjie", "zh": "连接直播", "en": "Lailianjie", "mode": "page",
             "domains": ["lailianjie.com"], "offline": True,
             "offline_zh": "域名已失效（原域名无 A 记录）", "offline_en": "Domain no longer resolves"},
            {"id": "laixiu", "zh": "来秀直播", "en": "Laixiu", "mode": "page",
             "domains": ["imkktv.com"]},
            {"id": "bcy", "zh": "半次元", "en": "Bcy", "mode": "page",
             "domains": ["bcy.net"], "offline": True,
             "offline_zh": "2023 年 7 月已停服", "offline_en": "Service shut down in July 2023"},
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
             "domains": ["twitch.tv"],
             "path": r"^/(?:videos/|[\w-]+/clip/|clip/)|^/(?!(?:directory|downloads?|pricing|turbo|login|signup|settings|search|prime|wallet|inventory|friends|messages|subscriptions|team|jobs|brand|creators|legal|privacy|terms|store|blog|support|videos|clips)(?:/|$))[A-Za-z0-9_]{3,25}/?$"},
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
             "domains": ["kick.com"],
             "path": r"^/(?:[\w-]+/)?videos/|^/[\w-]+/clips/|^/video/|^/(?!(?:categories|browse|following|dashboard|login|signup|search|settings|terms|privacy|about|help|brand|creator-dashboard|community-guidelines|dmca|cookie-policy|popout|videos|clips|vod|podcast)(?:/|$))[A-Za-z0-9_-]{3,30}/?$"},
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
            {"id": "soop", "zh": "SOOP Live", "en": "SOOP Live", "mode": "page",
             "domains": ["sooplive.co.kr", "sooplive.com", "afreecatv.com"],
             "path": r"^/(?:station/[^/]+|PLAYER/[^/]+|[^/]+/\d+|[A-Za-z0-9_]+/?)$"},
            {"id": "chzzk", "zh": "CHZZK", "en": "CHZZK", "mode": "page",
             "domains": ["chzzk.naver.com"], "path": r"/(?:live|video)/[A-Za-z0-9]+"},
            {"id": "twitcasting", "zh": "TwitCasting", "en": "TwitCasting", "mode": "page",
             "domains": ["twitcasting.tv"], "path": r"^/[A-Za-z0-9_]{2,}(?:/movie/\d+)?/?$"},
            {"id": "showroom", "zh": "SHOWROOM", "en": "SHOWROOM", "mode": "page",
             "domains": ["showroom-live.com"], "path": r"^/(?:r/[A-Za-z0-9_]+|room/profile)"},
            {"id": "17live", "zh": "17LIVE", "en": "17LIVE", "mode": "page",
             "domains": ["17.live"], "path": r"^/[A-Za-z0-9_]+/?$"},
            {"id": "langlive", "zh": "LangLive", "en": "LangLive", "mode": "page",
             "domains": ["lang.live"], "path": r"^/[A-Za-z0-9_]+/?$"},
            {"id": "picarto", "zh": "Picarto", "en": "Picarto", "mode": "page",
             "domains": ["picarto.tv"], "path": r"^/[A-Za-z0-9_]{2,}/?$"},
            {"id": "shopee_live", "zh": "Shopee Live", "en": "Shopee Live", "mode": "page",
             "domains": ["live.shopee.sg", "live.shopee.com.my", "live.shopee.co.th",
                         "live.shopee.ph", "live.shopee.vn", "live.shopee.tw",
                         "live.shopee.co.id", "shopee.sg", "shopee.com.my", "shopee.co.th",
                         "shopee.ph", "shopee.vn", "shopee.tw", "shopee.co.id"],
             "path": r"/(?:share|product|live|session|uid)"},
            {"id": "patreon", "zh": "Patreon", "en": "Patreon", "mode": "page",
             "domains": ["patreon.com"], "path": r"/(?:[^/]+/)?posts/(?:[\w-]+-)?\d+"},
            {"id": "eporner", "zh": "Eporner", "en": "Eporner", "mode": "page",
             "domains": ["eporner.com"], "path": r"/video-|/hd-"},
            {"id": "xvideos", "zh": "XVideos", "en": "XVideos", "mode": "page",
             "domains": ["xvideos.com"]},
            {"id": "streamtape", "zh": "StreamTape", "en": "StreamTape", "mode": "page",
             "domains": ["streamtape.com", "streamta.pe"]},
            {"id": "pornhub", "zh": "PH", "en": "PH", "mode": "page",
             "domains": ["pornhub.com"]},
            {"id": "udn", "zh": "联合新闻网UDN", "en": "UDN Video", "mode": "page",
             "domains": ["udn.com", "video.udn.com"], "path": r"/news/|/video/"},
            {"id": "zingmp3", "zh": "Zing MP3", "en": "Zing MP3", "mode": "page",
             "domains": ["zingmp3.vn", "mp3.zing.vn"], "path": r"/(?:bai-hat|video-clip|embed)/"},
            {"id": "pixivision", "zh": "pixivision", "en": "pixivision", "mode": "page",
             "domains": ["pixivision.net"], "path": r"/a/"},
            {"id": "bigo", "zh": "Bigo Live", "en": "Bigo Live", "mode": "page",
             "domains": ["bigo.tv", "bigovideo.tv"]},
            {"id": "pandatv", "zh": "PandaTV", "en": "PandaTV", "mode": "page",
             "domains": ["pandalive.co.kr"]},
            {"id": "winktv", "zh": "WinkTV", "en": "WinkTV", "mode": "page",
             "domains": ["winktv.co.kr"]},
            {"id": "flextv", "zh": "FlexTV / TTingLive", "en": "FlexTV / TTingLive", "mode": "page",
             "domains": ["flextv.co.kr", "ttinglive.com"]},
            {"id": "popkontv", "zh": "PopkonTV", "en": "PopkonTV", "mode": "page",
             "domains": ["popkontv.com"]},
            {"id": "liveme", "zh": "LiveMe", "en": "LiveMe", "mode": "page",
             "domains": ["liveme.com"]},
            {"id": "faceit", "zh": "FACEIT", "en": "FACEIT", "mode": "page",
             "domains": ["faceit.com"], "path": r"/stream"},
        ],
    },
    {
        "id": "global_short",
        "zh": "国外短视频与社交",
        "en": "Global short video & social",
        "sites": [
            {"id": "tiktok", "zh": "TikTok", "en": "TikTok", "mode": "page",
             "domains": ["tiktok.com"],
             "path": r"/(?:@[^/]+/(?:video/\d+|live)|v/\d+|t/[A-Za-z0-9]+|embed/(?:v2|v3)/\d+)"},
            {"id": "threads", "zh": "Threads", "en": "Threads", "mode": "page",
             "domains": ["threads.net", "threads.com"], "path": r"/@[^/]+/post/[A-Za-z0-9_-]+"},
            {"id": "instagram", "zh": "Instagram", "en": "Instagram", "mode": "page",
             "domains": ["instagram.com"], "path": r"/(?:p|reel|reels|tv)/[A-Za-z0-9_-]+"},
            {"id": "facebook", "zh": "Facebook", "en": "Facebook", "mode": "page",
             "domains": ["facebook.com", "fb.watch"],
             "path": r"/(?:watch|reel|videos?|share/(?:v|r|reel)|story)(?:/|$)|/[^/]+/videos/"},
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

# 海外站点集合：global_* / tv_course 全部，以及 news_media 中剔除国内媒体
_DOMESTIC_NEWS_IDS = {"cgtn", "qqnews", "huanqiu", "iqilu", "chinadaily",
                      "people_video", "xinhua_video"}
OVERSEAS_SITE_IDS = frozenset(
    site["id"]
    for cat in CATEGORIES
    if cat.get("id") in ("global_video", "global_short", "tv_course")
    for site in cat.get("sites", [])
) | frozenset(
    site["id"]
    for cat in CATEGORIES if cat.get("id") == "news_media"
    for site in cat.get("sites", []) if site.get("id") not in _DOMESTIC_NEWS_IDS
)


def is_overseas_site(site_id):
    return str(site_id or "") in OVERSEAS_SITE_IDS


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


def native_adapter_map():
    """v4.1.0：站点 id → 原生提取适配器信息（来自 site_extractors.NATIVE_ADAPTER_INFO）。
    延迟导入避免循环依赖；模块缺失时返回空表（老版本/裁剪包不受影响）。"""
    try:
        import site_extractors as _se
        return {str(x.get("site_id")): dict(x) for x in _se.adapter_info() if x.get("site_id")}
    except Exception:
        return {}


def has_native_extractor(site_id):
    """该站点是否有内置原生提取适配器（视频或直播）。"""
    try:
        import site_extractors as _se
        return bool(_se.has_extractor(site_id))
    except Exception:
        return False


def all_sites():
    out = []
    native_map = native_adapter_map()
    for cat in CATEGORIES:
        for site in cat["sites"]:
            item = dict(site)
            item["category"] = cat["id"]
            item["category_zh"] = cat["zh"]
            item["category_en"] = cat["en"]
            if site.get("id") in native_map:
                item["native"] = native_map[site["id"]]
            out.append(item)
    return out


def count_sites():
    return sum(len(cat["sites"]) for cat in CATEGORIES)


def is_site_offline(site_id):
    """站点是否已停服/域名失效（如半次元、连接直播）。"""
    site = site_by_id(site_id)
    return bool(site and site.get("offline"))


def offline_sites():
    return [site for cat in CATEGORIES for site in cat["sites"] if site.get("offline")]


def count_active_sites():
    return sum(1 for cat in CATEGORIES for site in cat["sites"] if not site.get("offline"))


def site_en_map():
    return {site["zh"]: site["en"] for cat in CATEGORIES for site in cat["sites"]}


# Author / 作者: Glum Ghost (666906) — https://github.com/666906（欢迎关注 / Follow）
def site_by_id(site_id):
    for cat in CATEGORIES:
        for site in cat["sites"]:
            if site["id"] == site_id:
                return site
    return None

# ======================================================================
# 逐站适配配置（Cookie 域、登录 Cookie 名、Origin/Referer、媒体 CDN 域）
# ======================================================================
# 每个注册站点都有一条显式配置，字段说明：
#   cookie_extras : 除站点域名外，下载/刷新该站时需要一并纳入的关联 Cookie 域
#   auth_cookies  : 该站常见登录态/会话 Cookie 名（用于排序、诊断与日志提示，不强制存在）
#   origin        : 浏览器请求缺少 Origin 时用于该站的默认 Origin
#   referer       : 浏览器请求缺少 Referer 时用于该站的默认 Referer（页面任务仍优先用实际页面 URL）
#   media_domains : 该站常见媒体 CDN 域名，用于把通用嗅探任务识别回对应站点并套用本配置
# 尚未确认公开 Cookie 名的站点保持空的 auth_cookies，只做真实可验证的域级/Cookie 属性级适配。
_ADAPTER_TABLE = {
    # ---- 国内视频平台 ----
    "bilibili": (["bilivideo.com", "bilivideo.cn", "hdslb.com", "biliapi.net", "biliimg.com"],
                 ["SESSDATA", "bili_jct", "DedeUserID", "DedeUserID__ckMd5", "buvid3", "buvid4",
                  "b_nut", "b_lsid", "_uuid", "buvid_fp"],
                 "https://www.bilibili.com", "https://www.bilibili.com/",
                 ["bilivideo.com", "bilivideo.cn", "hdslb.com", "biliapi.net"]),
    "xigua": (["ixiguavideo.com", "douyinvod.com", "bytecdn.cn", "byteimg.com", "bytedance.com",
               "pstatp.com", "snssdk.com"],
              ["sessionid", "sessionid_ss", "ttwid", "passport_csrf_token", "odin_tt"],
              "https://www.ixigua.com", "https://www.ixigua.com/",
              ["ixiguavideo.com", "douyinvod.com", "bytecdn.cn", "byteimg.com", "pstatp.com"]),
    "tencent": (["qq.com", "gtimg.com", "video.qq.com", "tc.qq.com"],
                ["vqq_vusession", "vqq_access_token", "vqq_openid", "vqq_appid", "vqq_vuserinfo",
                 "pgv_pvid", "pgv_info", "qq_dwguid"],
                "https://v.qq.com", "https://v.qq.com/",
                ["qq.com", "gtimg.com", "video.qq.com"]),
    "iqiyi": (["iqiyipic.com", "qiyipic.com", "71.am"],
              ["P00001", "P00002", "P00003", "P00010", "QC005", "QC006", "QP0027", "__dfp", "QP0015"],
              "https://www.iqiyi.com", "https://www.iqiyi.com/",
              ["iqiyi.com", "iqiyipic.com", "qiyipic.com", "71.am"]),
    "youku": (["ykimg.com", "tudou.com"],
              ["__ysuid", "loginkey", "cna", "__ayft", "__aysid", "P_pck_rm", "__arcms", "isg", "yluid"],
              "https://www.youku.com", "https://www.youku.com/",
              ["youku.com", "ykimg.com", "tudou.com"]),
    "mgtv": (["hitv.com"],
             ["MUID", "STOKEN", "__MQ", "_mgtv_access_token", "mgtv_user_id"],
             "https://www.mgtv.com", "https://www.mgtv.com/",
             ["mgtv.com", "hitv.com"]),
    "acfun": (["acfunchina.com", "aixifan.com"],
              ["acPasstoken", "acPassToken", "auth_key", "acUsername", "acSecurity", "acNicky"],
              "https://www.acfun.cn", "https://www.acfun.cn/",
              ["acfun.cn", "acfunchina.com", "aixifan.com"]),
    "huya": (["huyacdn.com", "msstatic.com", "huya.com.cn"],
             ["udb_uid", "udb_session", "huya_uid", "hy_aid", "hy_session", "yyuid"],
             "https://www.huya.com", "https://www.huya.com/",
             ["huya.com", "huyacdn.com", "msstatic.com"]),
    "douyu": (["douyucdn.cn", "douyucdn.com", "douyutv.com"],
              ["acf_uid", "acf_username", "acf_ltkid", "acf_auth", "dy_auth", "dy_uid", "pitid"],
              "https://www.douyu.com", "https://www.douyu.com/",
              ["douyu.com", "douyucdn.cn", "douyucdn.com", "douyutv.com"]),
    "cctv": (["cctv.com", "cntv.cn", "cctv.cn", "cctvpic.com"],
             ["JSESSIONID"], "https://tv.cctv.com", "https://tv.cctv.com/",
             ["cctv.com", "cntv.cn", "cctv.cn", "cctvpic.com"]),
    "yangshipin": (["yangshipin.com"], ["JSESSIONID"],
                   "https://www.yangshipin.cn", "https://www.yangshipin.cn/",
                   ["yangshipin.cn", "yangshipin.com"]),
    "sohu": (["sohu.com", "sohucs.com", "itc.cn"],
             ["ppinf", "pprdig", "ppri", "SUV", "gidinf", "t_uv_id"],
             "https://tv.sohu.com", "https://tv.sohu.com/",
             ["sohu.com", "sohucs.com", "itc.cn"]),
    "letv": (["le.com", "letvimg.com", "hitv.com"],
             ["sso_sdk_tx_lt", "sso_sdk_tx_uid", "JSESSIONID"],
             "https://www.letv.com", "https://www.letv.com/",
             ["letv.com", "le.com", "letvimg.com"]),
    "pptv": (["pptv.cn", "ppimg.com"], ["PPTVSESSION", "JSESSIONID"],
             "https://www.pptv.com", "https://www.pptv.com/",
             ["pptv.com", "pptv.cn", "ppimg.com"]),
    "migu": (["migu.cn", "migucloud.com"],
             ["JSESSIONID", "migu_session"],
             "https://www.miguvideo.com", "https://www.miguvideo.com/",
             ["miguvideo.com", "migu.cn", "migucloud.com"]),
    "phoenix": (["ifeng.com", "ifengimg.com", "feng.com"], ["JSESSIONID"],
                "https://v.ifeng.com", "https://v.ifeng.com/",
                ["ifeng.com", "ifengimg.com", "feng.com"]),
    "sina": (["sina.com.cn", "sinaimg.cn", "weibo.com", "weibocdn.com"],
             ["SUB", "SUBP", "ALF", "visitor"],
             "https://video.sina.com.cn", "https://video.sina.com.cn/",
             ["sina.com.cn", "sinaimg.cn", "weibocdn.com"]),
    "netease": (["163.com", "126.net", "127.net", "163yun.com"],
                ["NTES_SESS", "NTES_YD_SESS", "S_INFO", "P_INFO", "MUSIC_U"],
                "https://v.163.com", "https://v.163.com/",
                ["163.com", "126.net", "127.net"]),
    "1905": (["m1905.com", "1905.net"], ["JSESSIONID"],
             "https://www.1905.com", "https://www.1905.com/",
             ["1905.com", "m1905.com"]),
    "haokan": (["baidu.com", "bdstatic.com", "bcebos.com", "bdurl.com"],
               ["BAIDUID", "BAIDUID_BFESS", "BDUSS", "BDUSS_BFESS", "STOKEN", "PSTM", "ZFY",
                "BIDUPSID", "H_PS_PSSID"],
               "https://haokan.baidu.com", "https://haokan.baidu.com/",
               ["baidu.com", "bdstatic.com", "bcebos.com"]),
    "baidu_video": (["baidu.com", "bdstatic.com", "bcebos.com", "bdurl.com"],
                    ["BAIDUID", "BAIDUID_BFESS", "BDUSS", "BDUSS_BFESS", "STOKEN", "PSTM", "ZFY",
                     "BIDUPSID", "H_PS_PSSID"],
                    "https://mbd.baidu.com", "https://mbd.baidu.com/",
                    ["baidu.com", "bdstatic.com", "bcebos.com"]),
    "baidu_baike": (["baidu.com", "bdstatic.com", "bcebos.com", "bdurl.com"],
                    ["BAIDUID", "BAIDUID_BFESS", "BDUSS", "BDUSS_BFESS", "STOKEN", "PSTM", "ZFY",
                     "BIDUPSID", "H_PS_PSSID"],
                    "https://baike.baidu.com", "https://baike.baidu.com/",
                    ["baidu.com", "bdstatic.com", "bcebos.com"]),
    # ---- 国内短视频与社区 ----
    "douyin": (["douyin.com", "iesdouyin.com", "douyinvod.com", "douyinpic.com", "douyincdn.com",
                "byteimg.com", "bytecdn.cn", "bytedance.com", "pstatp.com", "snssdk.com", "amemv.com"],
               ["sessionid", "sessionid_ss", "ttwid", "passport_csrf_token", "passport_csrf_token_default",
                "msToken", "odin_tt", "s_v_web_id", "__ac_nonce", "__ac_signature", "sid_guard",
                "uid_tt", "sid_tt"],
               "https://www.douyin.com", "https://www.douyin.com/",
               ["douyinvod.com", "douyinpic.com", "douyincdn.com", "byteimg.com", "bytecdn.cn",
                "pstatp.com"]),
    "kuaishou": (["gifshow.com", "yximgs.com", "kwimgs.com", "kwaicdn.com", "kuaishouapp.com"],
                 ["did", "didv", "kuaishou.server.web_st", "kuaishou.server.webday7_st", "kpf",
                  "clientid", "userId", "passToken", "kuaishou.web.cp.api_st"],
                 "https://www.kuaishou.com", "https://www.kuaishou.com/",
                 ["yximgs.com", "kwimgs.com", "kwaicdn.com", "gifshow.com"]),
    "weibo": (["weibo.com", "weibo.cn", "weibocdn.com", "sinaimg.cn", "weibocdn.cn"],
              ["SUB", "SUBP", "SSOLoginState", "ALF", "WBPSESS", "XSRF-TOKEN", "WBSTORAGE_1_5"],
              "https://weibo.com", "https://weibo.com/",
              ["weibo.com", "weibocdn.com", "sinaimg.cn", "weibo.cn"]),
    "xiaohongshu": (["xhscdn.com", "xhsimg.com", "xhslink.com"],
                    ["a1", "web_session", "webId", "gid", "xsecappid", "customerClientId",
                     "abRequestId", "websectiga"],
                    "https://www.xiaohongshu.com", "https://www.xiaohongshu.com/",
                    ["xiaohongshu.com", "xhscdn.com", "xhsimg.com"]),
    "zhihu": (["zhimg.com"], ["z_c0", "d_c0", "_zap", "__snaker__id", "gdxidpyhxdE", "q_c1"],
              "https://www.zhihu.com", "https://www.zhihu.com/",
              ["zhihu.com", "zhimg.com"]),
    "toutiao": (["toutiaoimg.com", "byteimg.com", "bytedance.com", "pstatp.com", "snssdk.com",
                 "ixigua.com"],
                ["sessionid", "sessionid_ss", "ttwid", "passport_csrf_token", "msToken", "odin_tt",
                 "s_v_web_id"],
                "https://www.toutiao.com", "https://www.toutiao.com/",
                ["toutiao.com", "toutiaoimg.com", "byteimg.com", "pstatp.com"]),
    "pearvideo": (["pearvideo.com.cn"], ["JSESSIONID"],
                  "https://www.pearvideo.com", "https://www.pearvideo.com/",
                  ["pearvideo.com", "pearvideo.com.cn"]),
    "meipai": (["meitudata.com"], ["JSESSIONID"],
               "https://www.meipai.com", "https://www.meipai.com/",
               ["meipai.com", "meitudata.com"]),
    "weishi": (["qq.com", "gtimg.com"],
               ["vqq_vusession", "pgv_pvid", "qq_dwguid", "o_cookie", "pac_uid"],
               "https://weishi.qq.com", "https://weishi.qq.com/",
               ["qq.com", "gtimg.com"]),
    "pipixia": (["pipixia.com", "byteimg.com"], ["JSESSIONID"],
                "https://www.pipix.com", "https://www.pipix.com/",
                ["pipix.com", "pipixia.com"]),
    "douban": (["douban.com", "doubanio.com"], ["dbcl2", "ck", "bid", "push_notification_code"],
               "https://movie.douban.com", "https://movie.douban.com/",
               ["douban.com", "doubanio.com"]),
    "thepaper": (["paperimg.cn"], ["JSESSIONID"],
                 "https://www.thepaper.cn", "https://www.thepaper.cn/",
                 ["thepaper.cn", "paperimg.cn"]),
    # ---- 国外综合视频 ----
    "youtube": (["youtube.com", "youtu.be", "googlevideo.com", "ytimg.com", "ggpht.com",
                 "googleusercontent.com"],
                ["SID", "HSID", "SSID", "APISID", "SAPISID", "__Secure-1PSID", "__Secure-3PSID",
                 "__Secure-1PAPISID", "__Secure-3PAPISID", "LOGIN_INFO", "VISITOR_INFO1_LIVE",
                 "VISITOR_PRIVACY_METADATA", "PREF", "SIDCC", "__Secure-1PSIDCC", "__Secure-3PSIDCC",
                 "YSC"],
                "https://www.youtube.com", "https://www.youtube.com/",
                ["googlevideo.com", "ytimg.com", "ggpht.com", "googleusercontent.com"]),
    "x": (["x.com", "twitter.com", "twimg.com", "t.co", "twitterusercontent.com"],
          ["auth_token", "ct0", "twid", "guest_id", "guest_id_marketing", "guest_id_ads",
           "personalization_id", "kdt", "lang", "night_mode"],
          "https://x.com", "https://x.com/",
          ["twimg.com", "twitter.com", "x.com", "t.co"]),
    "vimeo": (["vimeocdn.com", "vimeoasset.com"], ["vimeo", "vimeo_player", "session"],
              "https://vimeo.com", "https://vimeo.com/",
              ["vimeocdn.com", "vimeo.com"]),
    "dailymotion": (["dai.ly", "dmcdn.net", "dm-event.net"], ["dmVr", "session_id", "_ck"],
                    "https://www.dailymotion.com", "https://www.dailymotion.com/",
                    ["dmcdn.net", "dai.ly"]),
    "twitch": (["twitch.tv", "ttvnw.net", "jtvnw.net", "twitchcdn.net", "twitchsvc.net"],
               ["auth-token", "persistent", "session_id", "twilight-user", "unique_id",
                "unique_id_durable", "server_session_id"],
               "https://www.twitch.tv", "https://www.twitch.tv/",
               ["ttvnw.net", "jtvnw.net", "twitchcdn.net", "twitchsvc.net"]),
    "rumble": (["rumblecdn.com"], ["session"],
               "https://rumble.com", "https://rumble.com/",
               ["rumble.com", "rumblecdn.com"]),
    "odysee": (["lbry.tv", "lbry.com", "lbryplayer.xyz"], ["session"],
               "https://odysee.com", "https://odysee.com/",
               ["odysee.com", "lbry.tv", "lbryplayer.xyz"]),
    "bitchute": (["bchcdn.com"], ["sessionid", "csrftoken"],
                 "https://www.bitchute.com", "https://www.bitchute.com/",
                 ["bitchute.com", "bchcdn.com"]),
    "newgrounds": (["ngfiles.com"], ["NGSTATION"],
                   "https://www.newgrounds.com", "https://www.newgrounds.com/",
                   ["newgrounds.com", "ngfiles.com"]),
    "archive": ([], ["logged-in-user", "logged-in-sig", "test-cookie"],
                "https://archive.org", "https://archive.org/",
                ["archive.org"]),
    "coub": (["coubstatic.com"], ["_coub_session"],
             "https://coub.com", "https://coub.com/",
             ["coub.com", "coubstatic.com"]),
    "vevo": (["vv-vids.com"], ["vevo_session"],
             "https://www.vevo.com", "https://www.vevo.com/",
             ["vevo.com", "vv-vids.com"]),
    "niconico": (["nimg.jp", "dmc.nico"], ["user_session", "nicosid", "_guest_id", "player"],
                 "https://www.nicovideo.jp", "https://www.nicovideo.jp/",
                 ["nimg.jp", "dmc.nico", "nicovideo.jp"]),
    "abema": (["abema.io", "abema-tv.com"], ["ABEMA_SESSION", "abema_session"],
              "https://abema.tv", "https://abema.tv/",
              ["abema.tv", "abema.io"]),
    "tver": (["tver.co.jp"], ["JSESSIONID"],
             "https://tver.jp", "https://tver.jp/",
             ["tver.jp"]),
    "naver": (["naver.com", "naver.net", "pstatic.net"], ["NID_AUT", "NID_SES", "NID_JKL", "NID_WRT"],
              "https://tv.naver.com", "https://tv.naver.com/",
              ["naver.com", "naver.net", "pstatic.net"]),
    "soop": (["sooplive.com", "afreecatv.com"],
             ["PHPSESSID", "PDBOXTOKEN", "RDB"],
             "https://play.sooplive.co.kr", "https://play.sooplive.co.kr/",
             ["sooplive.co.kr", "sooplive.com", "afreecatv.com"]),
    "chzzk": (["naver.com", "naver.net", "pstatic.net"],
              ["NID_AUT", "NID_SES", "NID_JKL", "NID_WRT"],
              "https://chzzk.naver.com", "https://chzzk.naver.com/",
              ["chzzk.naver.com", "naver.com", "naver.net"]),
    "twitcasting": (["twitcasting.tv", "twitcmap.jp"], ["cs_session", "tc_common"],
                    "https://twitcasting.tv", "https://twitcasting.tv/",
                    ["twitcasting.tv", "twitcmap.jp"]),
    "showroom": (["showroom-live.com", "showroom.jp"], ["session_id", "SHOWROOM_SSL"],
                 "https://www.showroom-live.com", "https://www.showroom-live.com/",
                 ["showroom-live.com", "showroom.jp"]),
    "17live": (["17app.co", "17.live"], ["accessToken"],
               "https://17.live", "https://17.live/",
               ["17app.co", "17.live"]),
    "langlive": (["langlive.com", "lang.live"], ["session_id"],
                 "https://www.lang.live", "https://www.lang.live/",
                 ["lang.live", "langlive.com"]),
    "picarto": (["picarto.tv"], ["session_token", "picarto"],
                "https://picarto.tv", "https://picarto.tv/",
                ["picarto.tv"]),
    "shopee_live": (["shopee.sg", "shopee.com.my", "shopee.co.th", "shopee.ph", "shopee.vn",
                     "shopee.tw", "shopee.co.id", "susercontent.com"],
                    ["SPC_CDS", "SPC_U", "SPC_F", "SPC_T_ID"],
                    "https://live.shopee.sg", "https://live.shopee.sg/",
                    ["shopee.sg", "shopee.com.my", "shopee.co.th", "shopee.ph", "shopee.vn",
                     "shopee.tw", "shopee.co.id", "susercontent.com"]),
    "kick": (["kickcdn.com"], ["kick_session", "XSRF-TOKEN"],
             "https://kick.com", "https://kick.com/",
             ["kick.com", "kickcdn.com"]),
    "iq": (["iqiyi.com", "iqiyipic.com", "qiyipic.com"],
           ["P00001", "P00002", "P00003", "QC005", "QC006", "QP0027", "__dfp"],
           "https://www.iq.com", "https://www.iq.com/",
           ["iq.com", "iqiyipic.com", "qiyipic.com", "iqiyi.com"]),
    "wetv": (["qq.com", "gtimg.com"],
             ["vqq_vusession", "vqq_access_token", "vqq_openid", "vqq_appid", "pgv_pvid", "pgv_info"],
             "https://wetv.vip", "https://wetv.vip/",
             ["wetv.vip", "qq.com", "gtimg.com"]),
    "tubi": (["tubi.io"], ["session"],
             "https://tubitv.com", "https://tubitv.com/",
             ["tubitv.com", "tubi.io"]),
    "pluto": (["pluto.stream"], ["sessionId"],
              "https://pluto.tv", "https://pluto.tv/",
              ["pluto.tv", "pluto.stream"]),
    "streamable": (["streamablecdn.com"], ["session"],
                   "https://streamable.com", "https://streamable.com/",
                   ["streamable.com", "streamablecdn.com"]),
    "imgur": (["imgur.io"], ["IMGURSESSION", "csrftoken"],
              "https://imgur.com", "https://imgur.com/",
              ["imgur.com", "imgur.io"]),
    "9gag": (["9cache.com", "9gagcdn.com"], ["session", "G_ENABLED_IDPS", "g_state"],
             "https://9gag.com", "https://9gag.com/",
             ["9gag.com", "9cache.com"]),
    "vidyard": ([], ["session"],
                "https://www.vidyard.com", "https://www.vidyard.com/",
                ["vidyard.com"]),
    "patreon": (["patreonusercontent.com"], ["session_id", "patreon_device_id"],
                "https://www.patreon.com", "https://www.patreon.com/",
                ["patreon.com", "patreonusercontent.com"]),
    # ---- 国外短视频与社交 ----
    "tiktok": (["tiktok.com", "tiktokcdn.com", "tiktokv.com", "byteoversea.com", "ibytedtos.com",
                "muscdn.com", "ttwstatic.com"],
               ["sessionid", "sessionid_ss", "sid_tt", "ttwid", "msToken", "tt_chain_token",
                "uid_tt", "sid_guard", "passport_csrf_token"],
               "https://www.tiktok.com", "https://www.tiktok.com/",
               ["tiktokcdn.com", "tiktokv.com", "byteoversea.com", "ibytedtos.com", "muscdn.com"]),
    "threads": (["cdninstagram.com", "fbcdn.net", "instagram.com", "meta.com"],
                ["sessionid", "csrftoken", "ds_user_id", "mid", "ig_did"],
                "https://www.threads.net", "https://www.threads.net/",
                ["cdninstagram.com", "fbcdn.net", "threads.net"]),
    "instagram": (["cdninstagram.com", "fbcdn.net", "facebook.com", "meta.com"],
                  ["sessionid", "csrftoken", "ds_user_id", "mid", "ig_did", "ig_nrcb", "rur"],
                  "https://www.instagram.com", "https://www.instagram.com/",
                  ["cdninstagram.com", "fbcdn.net", "instagram.com"]),
    "facebook": (["fb.watch", "fbcdn.net", "fbsbx.com", "messenger.com"],
                 ["c_user", "xs", "fr", "datr", "sb", "wd", "presence", "m_pixel_ratio"],
                 "https://www.facebook.com", "https://www.facebook.com/",
                 ["fbcdn.net", "fbsbx.com", "facebook.com"]),
    "reddit": (["redd.it", "redditmedia.com", "redditstatic.com"],
               ["reddit_session", "token_v2", "edgebucket", "loid", "session", "csv"],
               "https://www.reddit.com", "https://www.reddit.com/",
               ["redditmedia.com", "redd.it", "redditstatic.com"]),
    "vk": (["vkvideo.ru", "vk-cdn.net", "userapi.com"],
           ["remixsid", "remixlang", "remixnsid", "remixstid", "vk_refresh_token", "vk_session"],
           "https://vk.com", "https://vk.com/",
           ["vk-cdn.net", "userapi.com", "vkvideo.ru"]),
    "ok": (["okcdn.ru", "mycdn.me"], ["AUT", "VID"],
           "https://ok.ru", "https://ok.ru/",
           ["okcdn.ru", "mycdn.me"]),
    "pinterest": (["pinimg.com"], ["_pinterest_sess", "csrftoken", "_auth", "_b"],
                  "https://www.pinterest.com", "https://www.pinterest.com/",
                  ["pinimg.com", "pinterest.com"]),
    "tumblr": ([], ["tumblr_logged_in", "tumblr_uuid", "pfe"],
               "https://www.tumblr.com", "https://www.tumblr.com/",
               ["tumblr.com"]),
    "snapchat": (["snap.com", "sc-cdn.net"], ["_sc_session", "sc_at", "sc_csrf"],
                 "https://www.snapchat.com", "https://www.snapchat.com/",
                 ["sc-cdn.net", "snapchat.com"]),
    "likee": (["likee.com", "likee.mobi"], ["sessionid", "sessionid_ss", "ttwid"],
              "https://likee.video", "https://likee.video/",
              ["likee.video", "likee.com"]),
    "triller": (["trillerapp.com"], ["session"],
                "https://triller.co", "https://triller.co/",
                ["triller.co"]),
    "kwai": (["kwimgs.com", "kwaicdn.com"],
             ["kuaishou.server.web_st", "kpf", "clientid", "userId", "passToken", "did"],
             "https://www.kwai.com", "https://www.kwai.com/",
             ["kwimgs.com", "kwaicdn.com", "kwai.com"]),
    # ---- 新闻与媒体视频 ----
    "bbc": (["bbc.co.uk", "bbci.co.uk", "bbcimg.co.uk"],
            ["ckns_policy", "ckns_explicit", "bbc_news_logged_in"],
            "https://www.bbc.com", "https://www.bbc.com/",
            ["bbc.com", "bbc.co.uk", "bbci.co.uk", "bbcimg.co.uk"]),
    "cnn": (["cnn.io", "turner.com"], ["JSESSIONID"],
            "https://www.cnn.com", "https://www.cnn.com/",
            ["cnn.com", "cnn.io", "turner.com"]),
    "nbcnews": (["nbcuni.com", "msnbc.com"], ["JSESSIONID"],
                "https://www.nbcnews.com", "https://www.nbcnews.com/",
                ["nbcnews.com", "nbcuni.com", "msnbc.com"]),
    "abcnews": (["abcnews.go.com", "go.com", "abcnews.com"], ["JSESSIONID"],
                "https://abcnews.go.com", "https://abcnews.go.com/",
                ["abcnews.go.com", "go.com", "abcnews.com"]),
    "cbsnews": (["cbsistatic.com", "cbsi.com"], ["JSESSIONID"],
                "https://www.cbsnews.com", "https://www.cbsnews.com/",
                ["cbsnews.com", "cbsistatic.com"]),
    "foxnews": (["fncstatic.com", "fox.com"], ["JSESSIONID"],
                "https://www.foxnews.com", "https://www.foxnews.com/",
                ["foxnews.com", "fncstatic.com"]),
    "skynews": (["sky.com", "skynews.com"], ["JSESSIONID"],
                "https://news.sky.com", "https://news.sky.com/",
                ["sky.com"]),
    "reuters": (["reutersmedia.net", "thomsonreuters.com"], ["session", "JSESSIONID"],
                "https://www.reuters.com", "https://www.reuters.com/",
                ["reutersmedia.net", "reuters.com"]),
    "guardian": (["guim.co.uk", "guardian.co.uk"], ["GU_U", "GU_SO"],
                 "https://www.theguardian.com", "https://www.theguardian.com/",
                 ["theguardian.com", "guim.co.uk"]),
    "nytimes": (["nyt.com", "nytimg.com"], ["NYT-S", "nyt-a", "nyt-b", "myaccount-auth"],
                "https://www.nytimes.com", "https://www.nytimes.com/",
                ["nytimes.com", "nytimg.com"]),
    "washingtonpost": (["washpost.com", "wapo.st"], ["wapo-secure", "wp_session"],
                       "https://www.washingtonpost.com", "https://www.washingtonpost.com/",
                       ["washingtonpost.com", "washpost.com"]),
    "dw": (["dw.de", "dwcdn.net"], ["JSESSIONID"],
           "https://www.dw.com", "https://www.dw.com/",
           ["dw.com", "dwcdn.net"]),
    "aljazeera": (["aljazeera.net"], ["JSESSIONID"],
                  "https://www.aljazeera.com", "https://www.aljazeera.com/",
                  ["aljazeera.com", "aljazeera.net"]),
    "france24": ([], ["JSESSIONID"],
                 "https://www.france24.com", "https://www.france24.com/",
                 ["france24.com"]),
    "bloomberg": (["bbg.com"], ["session", "bbg_session"],
                  "https://www.bloomberg.com", "https://www.bloomberg.com/",
                  ["bloomberg.com", "bbg.com"]),
    "espn": (["espncdn.com", "go.com", "disney.com"], ["espn_s2", "SWID", "JSESSIONID"],
             "https://www.espn.com", "https://www.espn.com/",
             ["espncdn.com", "espn.com", "go.com"]),
    "ted": (["tedcdn.com", "ted.org"], ["JSESSIONID"],
            "https://www.ted.com", "https://www.ted.com/",
            ["tedcdn.com", "ted.com"]),
    "imdb": (["media-imdb.com", "amazon.com"],
             ["session-id", "session-token", "ubid-main", "at-main"],
             "https://www.imdb.com", "https://www.imdb.com/",
             ["media-imdb.com", "imdb.com"]),
    "nba": (["turner.com"], ["JSESSIONID"],
            "https://www.nba.com", "https://www.nba.com/",
            ["nba.com"]),
    "cgtn": (["cgtn.cn"], ["JSESSIONID"],
             "https://www.cgtn.com", "https://www.cgtn.com/",
             ["cgtn.com", "cgtn.cn"]),
    "qqnews": (["qq.com", "gtimg.com"],
               ["vqq_vusession", "pgv_pvid", "qq_dwguid", "o_cookie"],
               "https://news.qq.com", "https://news.qq.com/",
               ["qq.com", "gtimg.com"]),
    "huanqiu": (["huanqiu.com"], ["JSESSIONID"],
                "https://v.huanqiu.com", "https://v.huanqiu.com/",
                ["huanqiu.com"]),
    "iqilu": (["iqilu.com", "52iqilu.com"], ["JSESSIONID"],
              "https://v.iqilu.com", "https://v.iqilu.com/",
              ["iqilu.com"]),
    "chinadaily": ([], ["JSESSIONID"],
                   "https://www.chinadaily.com.cn", "https://www.chinadaily.com.cn/",
                   ["chinadaily.com.cn"]),
    "people_video": (["people.cn", "people.com.cn", "peoplevideo.cn", "peopledaily.com.cn"],
                     ["JSESSIONID"],
                     "https://v.people.cn", "https://v.people.cn/",
                     ["people.cn", "people.com.cn", "peoplevideo.cn"]),
    "xinhua_video": (["xinhuanet.com", "news.cn", "xinhua.org"], ["JSESSIONID"],
                     "https://www.xinhuanet.com", "https://www.xinhuanet.com/",
                     ["xinhuanet.com", "news.cn"]),
    # ---- 电视、课程与更多 ----
    "arte": ([], ["JSESSIONID", "arte_session"],
             "https://www.arte.tv", "https://www.arte.tv/",
             ["arte.tv"]),
    "ard": (["ardmediathek.de", "ard.de", "ardaudiothek.de"], ["JSESSIONID"],
            "https://www.ardmediathek.de", "https://www.ardmediathek.de/",
            ["ardmediathek.de", "ard.de"]),
    "zdf": (["zdfmediathek.de"], ["JSESSIONID", "zdf_session"],
            "https://www.zdf.de", "https://www.zdf.de/",
            ["zdf.de", "zdfmediathek.de"]),
    "francetv": (["france.tv", "francetv.fr"], ["JSESSIONID", "france_tv_session"],
                 "https://www.france.tv", "https://www.france.tv/",
                 ["france.tv", "francetv.fr"]),
    "rtve": (["rtveplay.com"], ["JSESSIONID"],
             "https://www.rtve.es", "https://www.rtve.es/",
             ["rtve.es"]),
    "svt": (["svtplay.se", "svt.se", "svtstatic.se"], ["JSESSIONID"],
            "https://www.svtplay.se", "https://www.svtplay.se/",
            ["svtplay.se", "svt.se"]),
    "nrk": (["nrk.no"], ["nrk_session", "JSESSIONID"],
            "https://tv.nrk.no", "https://tv.nrk.no/",
            ["nrk.no"]),
    "dr": ([], ["JSESSIONID"],
           "https://www.dr.dk", "https://www.dr.dk/",
           ["dr.dk"]),
    "udemy": (["udemycdn.com"],
              ["access_token", "dj_session_id", "csrftoken", "ud_user_jwt", "client_id"],
              "https://www.udemy.com", "https://www.udemy.com/",
              ["udemycdn.com", "udemy.com"]),
    "cbs": (["cbsi.com", "cbsistatic.com"], ["CBS_SESSION", "JSESSIONID"],
            "https://www.cbs.com", "https://www.cbs.com/",
            ["cbs.com", "cbsi.com", "cbsistatic.com"]),
    "mtv": (["mtvnservices.com"], ["JSESSIONID", "mtv_session"],
            "https://www.mtv.com", "https://www.mtv.com/",
            ["mtv.com", "mtvnservices.com"]),
    "yy": (["yy.com", "yy.com.cn"],
              ["hd_newui", "yyuid", "YY_UID"],
              "https://www.yy.com", "https://www.yy.com/",
              ["yy.com", "yy.com.cn"]),
    "baidu_live": (["baidu.com", "bdstatic.com", "baidustatic.com"],
              ["BAIDUID", "BDUSS", "STOKEN"],
              "https://live.baidu.com", "https://live.baidu.com/",
              ["baidu.com", "bdstatic.com", "baidustatic.com"]),
    "looklive": (["163.com", "126.net"],
              ["NTES_SESS", "NTES_YD_SESS", "P_INFO"],
              "https://look.163.com", "https://look.163.com/",
              ["163.com", "126.net"]),
    "geekbang": (["geekbang.org", "geekbang.com"],
              ["GCID", "GRID", "GATE_SESS"],
              "https://time.geekbang.org", "https://time.geekbang.org/",
              ["geekbang.org", "geekbang.com"]),
    "hupu": (["hupu.com", "hoopchina.com.cn"],
              ["_HUPU_SESS", "u", "uk"],
              "https://bbs.hupu.com", "https://bbs.hupu.com/",
              ["hupu.com", "hoopchina.com.cn"]),
    "tangdou": (["tangdou.com", "td-cdn.com"],
              ["tangdou_session", "JSESSIONID"],
              "https://www.tangdou.com", "https://www.tangdou.com/",
              ["tangdou.com", "td-cdn.com"]),
    "miaopai": (["miaopai.com", "sinaimg.cn"],
              ["SUB", "SUBP", "SUE"],
              "https://www.miaopai.com", "https://www.miaopai.com/",
              ["miaopai.com", "sinaimg.cn"]),
    "xinpianchang": (["xinpianchang.com", "xpcstatic.com"],
              ["xpc_token", "JSESSIONID"],
              "https://www.xinpianchang.com", "https://www.xinpianchang.com/",
              ["xinpianchang.com", "xpcstatic.com"]),
    "ximalaya": (["ximalaya.com", "xmcdn.com"],
              ["1&_token", "ximalaya_session"],
              "https://www.ximalaya.com", "https://www.ximalaya.com/",
              ["ximalaya.com", "xmcdn.com"]),
    "yinyuetai": (["yinyuetai.com", "yytcdn.com"],
              ["JSESSIONID", "yinyuetai_session"],
              "https://v.yinyuetai.com", "https://v.yinyuetai.com/",
              ["yinyuetai.com", "yytcdn.com"]),
    "blued": (["blued.cn", "blued.com"],
              ["blued_session", "token"],
              "https://app.blued.cn", "https://app.blued.cn/",
              ["blued.cn", "blued.com"]),
    "qiandurebo": (["qiandurebo.com"],
              ["PHPSESSID"],
              "https://qiandurebo.com", "https://qiandurebo.com/",
              ["qiandurebo.com"]),
    "maoerfm": (["missevan.com", "missevan.cn", "mcdn.com"],
              ["MUSESS", "missevan_session"],
              "https://fm.missevan.com", "https://fm.missevan.com/",
              ["missevan.com", "missevan.cn", "mcdn.com"]),
    "kugou": (["kugou.com", "fanxing.kugou.com"],
              ["KuGoo", "t", "userid"],
              "https://fanxing2.kugou.com", "https://fanxing2.kugou.com/",
              ["kugou.com", "fanxing.kugou.com"]),
    "huajiao": (["huajiao.com", "hjcdn.com"],
              ["huajiao_session", "uid"],
              "https://www.huajiao.com", "https://www.huajiao.com/",
              ["huajiao.com", "hjcdn.com"]),
    "liuxing": (["7u66.com", "5see.com"],
              ["PHPSESSID"],
              "https://www.7u66.com", "https://www.7u66.com/",
              ["7u66.com", "5see.com"]),
    "changliao": (["tlclw.com"],
              ["PHPSESSID"],
              "https://wap.tlclw.com", "https://wap.tlclw.com/",
              ["tlclw.com"]),
    "yingke": (["inke.cn", "inke.tv"],
              ["inke_session", "token"],
              "https://www.inke.cn", "https://www.inke.cn/",
              ["inke.cn", "inke.tv"]),
    "yinbo": (["ybw1666.com"],
              ["PHPSESSID"],
              "https://live.ybw1666.com", "https://live.ybw1666.com/",
              ["ybw1666.com"]),
    "haixiu": (["haixiutv.com", "lehaitv.com"],
              ["PHPSESSID", "token"],
              "https://www.haixiutv.com", "https://www.haixiutv.com/",
              ["haixiutv.com", "lehaitv.com"]),
    "vvxqiu": (["vvxqiu.com", "wasaixiu.com"],
              ["token", "vvstar_session"],
              "https://h5webcdn-pro.vvxqiu.com", "https://h5webcdn-pro.vvxqiu.com/",
              ["vvxqiu.com", "wasaixiu.com"]),
    "pplive": (["weimipopo.com", "catshow168.com"],
              ["token", "pplive_session"],
              "https://m.pp.weimipopo.com", "https://m.pp.weimipopo.com/",
              ["weimipopo.com", "catshow168.com"]),
    "sixroom": (["6.cn", "6rooms.com"],
              ["PHPSESSID", "sixroom_uid"],
              "https://v.6.cn", "https://v.6.cn/",
              ["6.cn", "6rooms.com"]),
    "taobao": (["taobao.com", "tb.cn", "alicdn.com"],
              ["_m_h5_tk", "_m_h5_tk_enc", "cookie2"],
              "https://www.taobao.com", "https://www.taobao.com/",
              ["taobao.com", "tb.cn", "alicdn.com"]),
    "jd": (["jd.com", "3.cn", "360buyimg.com"],
              ["pt_key", "pt_pin", "thor"],
              "https://lives.jd.com", "https://lives.jd.com/",
              ["jd.com", "3.cn", "360buyimg.com"]),
    "lianjie": (["lailianjie.com"],
              ["PHPSESSID"],
              "https://show.lailianjie.com", "https://show.lailianjie.com/",
              ["lailianjie.com"]),
    "laixiu": (["imkktv.com"],
              ["token", "PHPSESSID"],
              "https://www.imkktv.com", "https://www.imkktv.com/",
              ["imkktv.com"]),
    "bcy": (["bcy.net", "bcyimg.com"],
              ["bcy_session", "PHPSESSID"],
              "https://www.bcy.net", "https://www.bcy.net/",
              ["bcy.net", "bcyimg.com"]),
    "eporner": (["eporner.com", "eporner-cdn.com"],
              ["PHPSESSID"],
              "https://www.eporner.com", "https://www.eporner.com/",
              ["eporner.com", "eporner-cdn.com"]),
    "xvideos": (["xvideos.com", "xvideos-cdn.com", "vse-hdl.info"],
              ["PHPSESSID"],
              "https://www.xvideos.com", "https://www.xvideos.com/",
              ["xvideos.com", "xvideos-cdn.com", "vse-hdl.info"]),
    "streamtape": (["streamtape.com", "streamta.pe", "streamtape.to"],
              ["PHPSESSID"],
              "https://streamtape.com", "https://streamtape.com/",
              ["streamtape.com", "streamta.pe", "streamtape.to"]),
    "pornhub": (["pornhub.com", "phncdn.com"],
              ["PHPSESSID"],
              "https://www.pornhub.com", "https://www.pornhub.com/",
              ["pornhub.com", "phncdn.com"]),
    "udn": (["udn.com", "udn.com.tw", "udntv.com"],
              ["UDN_SESSION"],
              "https://video.udn.com", "https://video.udn.com/",
              ["udn.com", "udn.com.tw", "udntv.com"]),
    "zingmp3": (["zingmp3.vn", "mp3.zing.vn", "zmdcdn.me"],
              ["zpsid", "zpw_sek"],
              "https://zingmp3.vn", "https://zingmp3.vn/",
              ["zingmp3.vn", "mp3.zing.vn", "zmdcdn.me"]),
    "pixivision": (["pixivision.net", "pximg.net"],
              ["PHPSESSID"],
              "https://www.pixivision.net", "https://www.pixivision.net/",
              ["pixivision.net", "pximg.net"]),
    "bigo": (["bigo.tv", "bigovideo.tv", "bigo.sg"],
              ["bigo_session", "PHPSESSID"],
              "https://www.bigo.tv", "https://www.bigo.tv/",
              ["bigo.tv", "bigovideo.tv", "bigo.sg"]),
    "pandatv": (["pandalive.co.kr", "pandalive.com"],
              ["PHPSESSID"],
              "https://www.pandalive.co.kr", "https://www.pandalive.co.kr/",
              ["pandalive.co.kr", "pandalive.com"]),
    "winktv": (["winktv.co.kr", "winktv.com"],
              ["PHPSESSID"],
              "https://www.winktv.co.kr", "https://www.winktv.co.kr/",
              ["winktv.co.kr", "winktv.com"]),
    "flextv": (["flextv.co.kr", "ttinglive.com"],
              ["flx_oauth_access", "PHPSESSID"],
              "https://www.ttinglive.com", "https://www.ttinglive.com/",
              ["flextv.co.kr", "ttinglive.com"]),
    "popkontv": (["popkontv.com", "popkontv.co.kr"],
              ["PHPSESSID"],
              "https://www.popkontv.com", "https://www.popkontv.com/",
              ["popkontv.com", "popkontv.co.kr"]),
    "liveme": (["liveme.com", "liveme.co"],
              ["PHPSESSID"],
              "https://www.liveme.com", "https://www.liveme.com/",
              ["liveme.com", "liveme.co"]),
    "faceit": (["faceit.com", "faceit-cdn.net"],
              ["FACEIT_SESSION"],
              "https://www.faceit.com", "https://www.faceit.com/",
              ["faceit.com", "faceit-cdn.net"]),
}


def _dedup_list(items):
    out = []
    seen = set()
    for it in items or []:
        x = str(it or "").strip().lower().lstrip(".")
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


SITE_ADAPTERS = {}
for _cat in CATEGORIES:
    for _site in _cat["sites"]:
        _row = _ADAPTER_TABLE.get(_site["id"])
        if _row is None:
            # 容错：未来新增站点时至少保留站点自身域名和标准 HTTPS Origin，避免直接崩溃
            _extra, _auth, _origin, _referer, _media = [], [], "", "", []
        else:
            _extra, _auth, _origin, _referer, _media = _row
        _domains = _dedup_list(_site.get("domains", []))
        _cookie_domains = _dedup_list(list(_domains) + list(_extra or []))
        _origin = str(_origin or "").strip().rstrip("/")
        if not _origin and _domains:
            _origin = "https://www." + _domains[0]
        _referer = str(_referer or "").strip()
        if not _referer and _origin:
            _referer = _origin + "/"
        SITE_ADAPTERS[_site["id"]] = {
            "site_id": _site["id"],
            "zh": _site["zh"],
            "en": _site["en"],
            "mode": _site["mode"],
            "domains": list(_domains),
            "cookie_domains": _cookie_domains,
            "auth_cookies": list(_auth or []),
            "origin": _origin,
            "referer": _referer,
            "media_domains": _dedup_list(_media or []),
        }

# 媒体 CDN 域名 -> 站点（长域名优先，避免子域/共享域误匹配）
_MEDIA_LOOKUP = sorted(
    [(dom, sid) for sid, ad in SITE_ADAPTERS.items() for dom in ad.get("media_domains", [])],
    key=lambda pair: -len(pair[0]),
)

_SITE_BY_ID = {site["id"]: site for cat in CATEGORIES for site in cat["sites"]}

_LABEL_ALIASES = {
    "b站": "bilibili",
    "哔哩哔哩": "bilibili",
    "bilibili": "bilibili",
    "西瓜": "xigua",
    "西瓜视频": "xigua",
    "xigua": "xigua",
    "百度好看": "haokan",
    "好看视频": "haokan",
    "百度好看视频": "haokan",
    "百度视频": "baidu_video",
    "百度百科": "baidu_baike",
    "百度百科视频": "baidu_baike",
    "抖音": "douyin",
    "douyin": "douyin",
    "快手": "kuaishou",
    "kuaishou": "kuaishou",
    "微博": "weibo",
    "weibo": "weibo",
    "小红书": "xiaohongshu",
    "xiaohongshu": "xiaohongshu",
    "腾讯视频": "tencent",
    "tencent video": "tencent",
    "爱奇艺": "iqiyi",
    "iqiyi": "iqiyi",
    "优酷": "youku",
    "youku": "youku",
    "芒果tv": "mgtv",
    "芒果": "mgtv",
    "mango tv": "mgtv",
    "acfun": "acfun",
    "youtube": "youtube",
    "x": "x",
    "twitter": "x",
    "网页视频": "",
}
for _cat in CATEGORIES:
    for _site in _cat["sites"]:
        _LABEL_ALIASES.setdefault(str(_site["zh"]).strip().lower(), _site["id"])
        _LABEL_ALIASES.setdefault(str(_site["en"]).strip().lower(), _site["id"])


def site_id_from_label(label):
    key = str(label or "").strip().lower()
    sid = _LABEL_ALIASES.get(key)
    if sid:
        return sid
    # 兼容“站点 - 副标题”“B站 1080P”等日志/任务标签。
    # 前缀匹配必须使用至少 2 个字符的别名：否则单字符别名 "x" 会把 XHamster/Xvideos
    # 等完全无关站点误判为 X，进而套错 Referer/Origin 请求头。
    for k, v in sorted(_LABEL_ALIASES.items(), key=lambda kv: -len(kv[0])):
        if len(k) >= 2 and k != "网页视频" and key.startswith(k):
            return v
    return ""


def match_media_site(host):
    """按媒体 CDN 域名或站点域名匹配站点条目（忽略页面 path 限制）。"""
    h = str(host or "").lower().rstrip(".")
    if not h:
        return None
    # 先按站点自身域名精确匹配（如 mbd.baidu.com、weishi.qq.com），
    # 再用媒体 CDN 别名匹配（如 bilivideo.com、ttvnw.net、qpic CDN），避免共享父域抢走正确站点。
    site = match_site(h, None)
    if site is not None:
        return site
    for dom, sid in _MEDIA_LOOKUP:
        if _host_in(h, dom):
            return _SITE_BY_ID.get(sid)
    return None


def get_site_adapter(site_id=None, host=None, url=None, label=None):
    """按站点 id / 已明确的站点标签 / 域名 / URL 取得逐站适配配置（copy 防止调用方误改）。
    显式站点标签优先于媒体域名推断：共享父域媒体 CDN（如 qq.com 同时属于腾讯视频/微视）
    必须由观看页/任务标签决定归属，不能只凭 CDN 域名一刀切。"""
    site = None
    if site_id and site_id in SITE_ADAPTERS:
        return copy.deepcopy(SITE_ADAPTERS[site_id])
    if label:
        sid = site_id_from_label(label)
        if sid:
            return copy.deepcopy(SITE_ADAPTERS[sid])
    if url:
        try:
            import urllib.parse
            u = urllib.parse.urlparse(str(url))
            host = host or u.hostname or ""
        except Exception:
            pass
    if host:
        site = match_media_site(host)
    if site is None:
        return None
    return copy.deepcopy(SITE_ADAPTERS.get(site["id"]) or {})


def cookie_domains_for(site_id=None, host=None, url=None, label=None):
    ad = get_site_adapter(site_id=site_id, host=host, url=url, label=label)
    if ad:
        return list(ad.get("cookie_domains") or [])
    try:
        h = str(host or "").lower().rstrip(".")
        return [h] if h else []
    except Exception:
        return []


def auth_cookies_for(site_id=None, host=None, url=None, label=None):
    ad = get_site_adapter(site_id=site_id, host=host, url=url, label=label)
    return list(ad.get("auth_cookies") or []) if ad else []


def adapter_headers(site_id=None, host=None, url=None, label=None):
    """返回该站的默认 Referer / Origin（缺失时由插件/worker 回退使用）。"""
    ad = get_site_adapter(site_id=site_id, host=host, url=url, label=label)
    if not ad:
        return {}
    out = {}
    if ad.get("referer"):
        out["referer"] = ad["referer"]
    if ad.get("origin"):
        out["origin"] = ad["origin"]
    return out

