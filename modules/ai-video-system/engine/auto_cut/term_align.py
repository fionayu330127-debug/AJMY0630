"""Offline Chinese–Japanese term alignment and near-meaning matching.

Used by the clip matcher so a Chinese tag/filename can hit Japanese copy
(and the reverse), including close synonyms. No network or embedding model.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

# ---------------------------------------------------------------------------
# Normalization: CJK variants (JP shinjitai / CN simplified / a few traditional)
# ---------------------------------------------------------------------------

# Pivot is typically simplified Chinese when the characters differ.
_VARIANT_PAIRS = (
    "収收 納纳 転转 変变 経经 対对 気气 発发 従从 営营 単单 戦战 長长 "
    "門门 開开 関关 閉闭 間间 楽乐 動动 過过 進进 選选 軽轻 機机 術术 "
    "製制 質质 業业 場场 庫库 広广 処处 後后 復复 複复 雑杂 職职 売卖 "
    "買买 読读 語语 説说 話话 調调 識识 議议 計计 訂订 評评 試试 響响 "
    "順顺 預预 額额 類类 顕显 験验 熱热 焼烧 灯灯 圧压 択择 拡扩 撮摄 "
    "畳叠 疊叠 適适 優优 條条 条条 殘残 残残 殺杀 聲声 聲声 點点 図图 "
    "國国 學学 憲宪 廳厅 廣广 亞亚 義义 鄉乡 協协 與与 興兴 寫写 專专 "
    "帶带 滯滞 濟济 漢汉 滿满 漸渐 濕湿 灣湾 產产 畝亩 畢毕 畧略 畫画 "
    "異异 當当 療疗 發发 盡尽 監监 盤盘 確确 礙碍 離离 積积 穩稳 窮穷 "
    "競竞 筆笔 節节 範范 築筑 簡简 簽签 繫系 糧粮 約约 純纯 紙纸 級级 "
    "組组 結结 給给 統统 絵绘 絶绝 絡络 給给 絲丝 経经 継继 続续 維维 "
    "綱纲 網网 綻绽 締缔 編编 緩缓 緯纬 練练 縛缚 縫缝 縮缩 績绩 繁繁 "
    "織织 繕缮 繭茧 繰缲 罵骂 義义 習习 聖圣 聞闻 聯联 聰聪 聲声 職职 "
    "聽听 肅肃 脅胁 脈脉 脫脱 脳脑 腎肾 腫肿 腳脚 腸肠 膚肤 膠胶 膳膳 "
    "臥卧 臨临 臺台 與与 舉举 舊旧 艦舰 薬药 藝艺 蟲虫 蠶蚕 衆众 衛卫 "
    "補补 製制 複复 視视 覽览 觀观 觸触 訂订 計计 討讨 訓训 託托 記记 "
    "訟讼 訣诀 訪访 設设 許许 訳译 訴诉 診诊 証证 詐诈 詔诏 評评 詞词 "
    "詠咏 詢询 詣诣 試试 詩诗 話话 該该 詳详 誇夸 誉誉 誌志 認认 誓誓 "
    "誕诞 誘诱 語语 誠诚 誤误 説说 読读 課课 調调 談谈 請请 諒谅 論论 "
    "諦谛 諭谕 諮咨 諸诸 諾诺 謀谋 謁谒 謄誊 謙谦 講讲 謝谢 謡谣 謬谬 "
    "謹谨 識识 譜谱 警警 訳译 豐丰 貴贵 買买 貸贷 費费 賀贺 賃赁 賄贿 "
    "資资 賈贾 賊贼 賓宾 賜赐 賞赏 賠赔 賢贤 賦赋 質质 購购 贈赠 贓赃 "
    "趙赵 趂趁 趨趋 跡迹 踐践 踴踊 蹌跄 蹕跸 躡蹑 軀躯 車车 軌轨 軍军 "
    "軒轩 軟软 転转 軸轴 軽轻 較较 載载 輝辉 輪轮 輸输 轄辖 轅辕 轄辖 "
    "轉转 轎轿 辯辩 農农 辺边 達达 違违 遜逊 遠远 適适 遲迟 遷迁 "
    "選选 遺遗 遼辽 避避 還还 邑邑 郵邮 郷乡 鄧邓 鄭郑 鄰邻 酔醉 醸酿 "
    "釋释 金金 釘钉 釜釜 針针 釣钓 鈍钝 鉱矿 銭钱 鋳铸 鋼钢 錘锤 錠锭 "
    "錦锦 錨锚 錫锡 錬炼 錯错 録录 鍛锻 鍾钟 鎖锁 鎮镇 鏡镜 鐸铎 鐵铁 "
    "鑑鉴 長长 門门 閃闪 閉闭 開开 閏闰 閑闲 間间 閘闸 関关 閣阁 閥阀 "
    "閲阅 闇暗 闊阔 闌阑 疊叠 陽阳 陰阴 陸陆 陽阳 隊队 階阶 随随 際际 "
    "障障 隠隐 隣邻 隸隶 隻只 難难 雲云 電电 霊灵 霧雾 靑青 靜静 面面 "
    "靭韧 音音 韻韵 頁页 頂顶 頃顷 項项 順顺 須须 頌颂 預预 頑顽 頒颁 "
    "頓顿 領领 頭头 頻频 頼赖 題题 額额 顎颚 顔颜 顕显 願愿 類类 顧顾 "
    "風风 颯飒 飄飘 飛飞 食食 飢饥 飯饭 飲饮 飽饱 飾饰 養养 餌饵 餓饿 "
    "餘余 館馆 饅馒 饒饶 首首 香香 馬马 馳驰 馴驯 駐驻 騎骑 騒骚 験验 "
    "騰腾 驚惊 體体 髙高 髪发 鬥斗 鬧闹 鬱郁 魞鱼 鮮鲜 鯉鲤 鯛鲷 鯨鲸 "
    "鱒鳟 鱗鳞 鳥鸟 鳴鸣 鴨鸭 鴻鸿 鵬鹏 鶏鸡 鶴鹤 鷹鹰 麵面 麻麻 黃黄 "
    "黒黑 黽黾 竜龙 龜龟 龢和 痠酸 傢家 裡里 衚胡 衝冲 錶表 藉借 瞭了 "
    "餘余 遊游 於于 佔占 佈布 併并 來来 侖仑 侶侣 俠侠 倀伥 倆俩 倉仓 "
    "個个 們们 倫伦 偉伟 側侧 偵侦 偷偷 偽伪 傑杰 傖伧 傘伞 備备 傚效 "
    "傭佣 傳传 債债 傷伤 傾倾 僂偻 僅仅 僉佥 僑侨 僕仆 僑侨 儀仪 儂侬 "
    "億亿 儒儒 償偿 優优 儲储 儷俪 儼俨 兌兑 兗兖 內内 兩两 冊册 冪幂 "
    "凍冻 凜凛 凱凯 別别 刪删 剄刭 則则 剋克 剎刹 剛刚 剝剥 創创 劃划 "
    "劇剧 劉刘 劊刽 劍剑 劑剂 勁劲 動动 務务 勛勋 勝胜 勞劳 勢势 勤勤 "
    "勵励 勸劝 勻匀 包包 匭匦 匱匮 區区 協协 卷卷 厙厍 厭厌 厲厉 叄叁 "
    "參参 雙双 叢丛 口味 號号 吳吴 呂吕 員员 唄呗 唚吣 問问 啞哑 啟启 "
    "啢唡 喎㖞 喚唤 喪丧 喬乔 單单 喲哟 嗆呛 嗇啬 嗎吗 嗚呜 嘍喽 嘔呕 "
    "嘖啧 嘗尝 嘜唛 嘩哗 嘮唠 嘯啸 嘰叽 嘵哓 嘸呒 噅咴 噓嘘 噚㖊 噝咝 "
    "噠哒 噥哝 噦哕 噯嗳 噲哙 噴喷 噸吨 噹当 嚀咛 嚇吓 嚌哜 嚐尝 嚕噜 "
    "嚙啮 嚥咽 嚦呖 嚨咙 嚮向 嚴严 嚶嘤 儼俨 囁嗫 囑嘱 囅冁 囂嚣 園园 "
    "圓圆 圖图 團团 圇囵 國国 圍围 園园 圓圆 圖图 團团 壞坏 壟垄 壢坜 "
    "壩坝 壯壮 壺壶 壽寿 夠够 夢梦 夾夹 奐奂 奧奥 奪夺 奮奋 媽妈 婦妇 "
    "嫈莹 嫵妩 嫻娴 嬈娆 嬋婵 嬌娇 嬙嫱 嬡嫒 嬤嬷 嬪嫔 嬰婴 嬸婶 孌娈 "
    "孫孙 學学 孿孪 宮宫 寀采 寢寝 實实 寧宁 審审 寫写 寬宽 寵宠 寶宝 "
    "將将 專专 尋寻 對对 導导 尷尴 層层 屭屃 嶼屿 歲岁 嶠峤 嶸嵘 嶺岭 "
    "嶽岳 巋岿 巒峦 巔巅 巰巯 帥帅 師师 帳帐 帶带 幀帧 幃帏 幗帼 幘帻 "
    "幘帻 幫帮 幬帱 幪幪 幹干 幺么 廣广 廄厩 廝厮 廟庙 廠厂 廡庑 廢废 "
    "廣广 廬庐 廳厅 弒弑 彌弥 彎弯 彙汇 彔录 彥彦 彫雕 彿佛 後后 徑径 "
    "從从 徠徕 復复 徵征 徹彻 恆恒 恥耻 悅悦 悵怅 悶闷 悽凄 悵怅 悴悴 "
    "悵怅 惲恽 惻恻 惱恼 惼惼 慍愠 憤愤 憒愦 願愿 憖慭 憫悯 憮怃 憲宪 "
    "憶忆 懇恳 應应 懌怿 懍懔 懣懑 懞蒙 懲惩 懶懒 懷怀 懸悬 懺忏 懼惧 "
    "懾慑 戀恋 戇戆 戔戋 戧戗 戩戬 戰战 戲戏 戶户 扌手 挾挟 捫扪 掃扫 "
    "掄抡 掙挣 掛挂 採采 揀拣 揚扬 換换 揮挥 損损 搖摇 搗捣 搡掴 摜掼 "
    "摟搂 摯挚 摳抠 摶抟 摺折 摻掺 撝㧑 撟挢 撣掸 撥拨 撫抚 撻挞 撾挝 "
    "撿捡 擁拥 擄掳 擇择 擊击 擋挡 操操 摯挚 擠挤 擰拧 擺摆 擻擞 擴扩 "
    "擲掷 擾扰 攄摅 攖撄 攙搀 攔拦 攛撺 攜携 攝摄 攢攒 攤摊 攣挛 攪搅 "
    "攬揽 敗败 敵敌 數数 斂敛 斃毙 斕斓 斬斩 斷断 時时 晉晋 晝昼 暈晕 "
    "暉晖 暢畅 曖暧 曠旷 曜曜 書书 會会 朥朥 東东 杴锨 枱台 桿杆 梔栀 "
    "梘枧 條条 梟枭 梱捆 棄弃 棖枨 棗枣 棟栋 棧栈 棲栖 棶梾 槨椁 槀槁 "
    "槓杠 槥槥 槪概 樂乐 樑梁 樓楼 標标 樞枢 樣样 樸朴 樹树 樺桦 橈桡 "
    "橋桥 機机 橢椭 橫横 檉柽 檔档 檜桧 檢检 檣樯 檯台 檳槟 檸柠 檻槛 "
    "櫃柜 櫓橹 櫚榈 櫛栉 櫝椟 櫞橼 櫟栎 櫥橱 櫨栌 櫪枥 櫫橥 櫬榇 櫳栊 "
    "櫸榉 櫻樱 欄栏 權权 欒栾 欖榄 欞棂 欽钦 歐欧 歟欤 歡欢 歲岁 歷历 "
    "歸归 歿殁 殘残 殞殒 殤殇 殫殚 殮殓 殯殡 殲歼 殺杀 殻壳 毆殴 毿毵 "
    "氂牦 氈毡 氣气 氫氢 氬氩 氹凼 決决 況况 洶汹 浹浃 涇泾 涼凉 淀淀 "
    "淒凄 淚泪 淪沦 淶涞 淺浅 渙涣 減减 渦涡 測测 渾浑 湊凑 湞浈 湯汤 "
    "溈沩 準准 溝沟 溫温 溮浉 溳涢 溼湿 滄沧 滅灭 滌涤 滎荥 滬沪 滯滞 "
    "滲渗 滴滴 滷卤 滸浒 滻浐 滾滚 滿满 漁渔 漚沤 漢汉 漣涟 漬渍 漲涨 "
    "漵溆 漸渐 漿浆 潁颍 潑泼 潔洁 潕潕 潙沩 潛潜 潤润 潯浔 潰溃 潷滗 "
    "潿涠 澀涩 澆浇 澇涝 澗涧 澠渑 澤泽 澦滪 澩泶 澮浍 濁浊 濃浓 濜浕 "
    "濟济 濤涛 濫滥 濬浚 濰潍 濱滨 濺溅 濼泺 濾滤 瀅滢 瀆渎 瀉泻 瀋沈 "
    "瀏浏 瀕濒 瀘泸 瀝沥 瀟潇 瀠潆 瀦潴 瀧泷 瀨濑 瀰弥 瀲潋 瀾澜 灃沣 "
    "灄滠 灑洒 灕漓 灘滩 灝灏 灣湾 灤滦 灧滟 災灾 為为 烏乌 烴烃 無无 "
    "煉炼 煒炜 煙烟 煢茕 煥焕 煩烦 煬炀 熅煴 熒荧 熗炝 熱热 熲颎 熾炽 "
    "燁烨 燈灯 燉炖 燐磷 燒烧 燙烫 燜焖 營营 燦灿 燭烛 燴烩 燾焘 爍烁 "
    "爐炉 爛烂 爭争 爲为 爺爷 爾尔 牆墙 牘牍 牽牵 犖荦 犢犊 犧牺 狀状 "
    "狹狭 狽狈 猙狰 猶犹 猻狲 獁犸 獄狱 獅狮 獎奖 獨独 獪狯 獫猃 獵猎 "
    "獷犷 獸兽 獺獭 獻献 獼猕 玀猡 現现 琺珐 琿珲 瑋玮 瑒玚 瑣琐 瑤瑶 "
    "瑩莹 瑪玛 瑯琅 瑲玱 璉琏 璣玑 璦瑷 璫珰 環环 璽玺 瓊琼 瓏珑 瓔璎 "
    "瓚瓒 甌瓯 甕瓮 產产 産产 甦苏 甪甪 畝亩 畢毕 畧略 畫画 異异 當当 "
    "疇畴 疊叠 痙痉 痠酸 瘂痖 瘞瘗 瘡疮 瘧疟 瘺瘘 療疗 癆痨 癇痫 癉疸 "
    "癘疠 癟瘪 癡痴 癢痒 癤疖 癥症 癧疬 癩癞 癬癣 癭瘿 癮瘾 癰痈 癱瘫 "
    "癲癫 發发 皚皑 皺皱 皸皲 盜盗 盡尽 監监 盤盘 盧卢 睜睁 瞞瞒 瞭了 "
    "瞶瞆 瞼睑 矇蒙 矓眬 矚瞩 矯矫 礬矾 礦矿 礪砺 礫砾 礬矾 礎础 禮礼 "
    "禕祎 禰祢 禱祷 禿秃 秈籼 稅税 稈秆 稟禀 稨稨 種种 稱称 穀谷 穌稣 "
    "積积 穎颖 穡穑 穢秽 穩稳 穫获 窩窝 窪洼 窮穷 窯窑 窵窎 窶窭 窺窥 "
    "竄窜 竅窍 竇窦 竈灶 竊窃 竝并 競竞 筆笔 筍笋 筧笕 箏筝 節节 範范 "
    "築筑 篋箧 篔筼 篤笃 篩筛 篳筚 簀箦 簹筜 簡简 簣篑 簫箫 簷檐 簹筜 "
    "簽签 簾帘 籃篮 籌筹 籐藤 籟籁 籠笼 籤签 籬篱 籮箩 粵粤 糝糁 糞粪 "
    "糧粮 糰团 糲粝 糴籴 糶粜 糸丝 糾纠 紀纪 約约 紅红 紆纡 紋纹 納纳 "
    "紐纽 純纯 紗纱 紙纸 級级 紛纷 紜纭 紝纴 紡纺 紥扎 紬䌷 紮扎 細细 "
    "紱绂 紲绁 紳绅 紹绍 紺绀 紼绋 紿绐 絀绌 終终 組组 絆绊 絎绗 結结 "
    "絕绝 絛绦 絝绔 絞绞 絡络 絢绚 給给 絨绒 絰绖 統统 絲丝 絳绛 絹绢 "
    "綁绑 綃绡 綆绠 綈绨 綏绥 經经 綜综 綞缍 綠绿 綢绸 綣绻 綫线 綬绶 "
    "維维 綰绾 綱纲 網网 綳绷 綴缀 綵彩 綸纶 綺绮 綻绽 綽绰 綾绫 綿绵 "
    "緄绲 緇缁 緊紧 緋绯 緒绪 緓绬 緗缃 緘缄 緙缂 線线 緝缉 緞缎 締缔 "
    "緡缗 緣缘 緦缌 編编 緩缓 緬缅 緯纬 緱缑 緲缈 練练 緶缏 緹缇 緻致 "
    "縈萦 縉缙 縊缢 縋缒 縐绉 縑缣 縛缚 縝缜 縞缟 縟缛 縣县 縫缝 縭缡 "
    "縮缩 縱纵 縲缧 縵缦 縷缕 縹缥 總总 績绩 繃绷 繭茧 繒缯 織织 繕缮 "
    "繚缭 繞绕 繡绣 繢缋 繩绳 繪绘 繫系 繭茧 繰缲 繼继 繽缤 繾缱 纈缬 "
    "纊纩 續续 纍累 纏缠 纓缨 纔才 纖纤 纘缵 纜缆 缽钵 罈坛 罌罂 罰罚 "
    "罵骂 罷罢 羅罗 羆罴 羈羁 羋芈 羥羟 義义 習习 翹翘 耬耧 耮耢 聖圣 "
    "聞闻 聯联 聰聪 聲声 聳耸 聵聩 聶聂 職职 聽听 聾聋 肅肃 脅胁 脈脉 "
    "脛胫 脫脱 脹胀 腎肾 腖胨 腡脶 腦脑 腫肿 腳脚 腸肠 膃腽 膚肤 膠胶 "
    "膩腻 膽胆 膾脍 膿脓 臉脸 臍脐 臏膑 臕膘 臘腊 臚胪 臟脏 臠脔 臥卧 "
    "臨临 臺台 與与 興兴 舉举 舊旧 艙舱 艤舣 艦舰 艫舻 艱艰 艷艳 芻刍 "
    "苧苎 荍荞 荊荆 荳豆 莊庄 莖茎 莢荚 莧苋 華华 菴庵 萊莱 萬万 萹萹 "
    "葒荭 葉叶 葎葎 葤荮 葦苇 葯药 蔥葱 蓋盖 藍蓝 藿藿 薺荠 蕩荡 蕪芜 "
    "蕭萧 蕆蒇 蕑蕑 蕒荬 蕓芸 薈荟 薊蓟 薌芗 薑姜 薔蔷 薘荙 薟莶 薦荐 "
    "薩萨 薰熏 薺荠 藍蓝 藎荩 藝艺 藥药 藪薮 藴蕴 藶苈 藹蔼 藺蔺 蘄蕲 "
    "蘆芦 蘇苏 蘊蕴 蘋苹 蘚藓 蘞蔹 龍龙 龔龚 龕龛 "
    "體体 髮发 鬥斗 鬱郁 魚鱼 鮮鲜 鳥鸟 鳴鸣 鹽盐 麥麦 麵面 黃黄 黒黑 "
    "點点 黨党 齊齐 齒齿 齡龄 龍龙 龜龟"
)

def _build_variant_table() -> dict[str, str]:
    table: dict[str, str] = {}
    for pair in _VARIANT_PAIRS.split():
        if len(pair) < 2:
            continue
        src, dst = pair[0], pair[1]
        if src != dst:
            table[src] = dst
    return table


_VARIANT_TABLE = _build_variant_table()

_PUNCT_RE = re.compile(r"[。．！!？?，,、；;：:…·—\-~～\"'“”‘’「」『』（）()\[\]【】\s]+")
# Particles sitting between two kanji, e.g. 腰の痛 → 腰痛. Leaves okurigana alone.
_INTER_KANJI_PARTICLE = re.compile(r"(?<=[\u4e00-\u9fff])[のがをにはもでへとや](?=[\u4e00-\u9fff])")
# Symptom / state phrases that should collapse to a short core.
_COMPRESS_PATTERNS = tuple(
    (re.compile(pat), repl)
    for pat, repl in (
        (r"の痛み", "痛"),
        (r"が痛[いむ]", "痛"),
        (r"が痛い", "痛"),
        (r"く痛[いむ]", "痛"),
        (r"がつらい", "痛"),
        (r"がだるい", "だる"),
        (r"のこり", "こり"),
        (r"がこっている", "こり"),
        (r"がこる", "こり"),
        (r"の疲れ", "疲れ"),
        (r"が疲れた", "疲れ"),
        (r"が疲れ", "疲れ"),
        (r"のむくみ", "むくみ"),
        (r"がむくんで", "むくみ"),
        (r"を感じたら", ""),
        (r"を感じる", ""),
        (r"を感じ", ""),
        (r"に悩んで", ""),
        (r"でお悩み", ""),
        (r"にお悩み", ""),
        (r"で悩んで", ""),
    )
)

# Kanji too generic to carry a concept by themselves.
_GENERIC_KANJI = set(
    "用物者性化的会日本人大小中高新好後后前上下内外時时分年"
    "出入来來去回方式法力心意目手足口日月水火金木土風风雨"
    "一二三四五六七八九十百千万億とものこと"
)

_CJK_CHAR = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_KANJI_CHAR = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")


def _norm(text: str) -> str:
    """Light normalize: keep katakana long vowels so surface forms stay readable."""
    text = unicodedata.normalize("NFKC", text or "")
    text = text.casefold()
    text = _PUNCT_RE.sub("", text)
    text = re.sub(r"\s+", "", text)
    return text


def _strip_choon(text: str) -> str:
    return (text or "").replace("ー", "").replace("ｰ", "")


def _apply_variants(text: str) -> str:
    if not text:
        return ""
    return "".join(_VARIANT_TABLE.get(ch, ch) for ch in text)


def _compress(text: str) -> str:
    text = _apply_variants(_strip_choon(_norm(text)))
    for pat, repl in _COMPRESS_PATTERNS:
        text = pat.sub(repl, text)
    text = _INTER_KANJI_PARTICLE.sub("", text)
    return text


def pivot_text(text: str) -> str:
    """Normalize punctuation, variants, and light JP grammar for comparison."""
    return _compress(text)


# ---------------------------------------------------------------------------
# Bilingual concept clusters (ZH / JA / occasional EN)
# ---------------------------------------------------------------------------

# Each tuple is one concept: any member can match any other member.
_CLUSTERS: tuple[tuple[str, ...], ...] = (
    # Body symptoms — back / lumbar (canonical user example)
    (
        "腰酸背痛",
        "腰酸",
        "腰痛",
        "背痛",
        "腰背酸痛",
        "腰部疼痛",
        "腰部酸痛",
        "腰肌劳损",
        "腰肌勞損",
        "腰椎疼痛",
        "腰疼",
        "腰部痛",
        "腰の痛み",
        "腰が痛い",
        "腰が痛む",
        "腰痛い",
        "腰がつらい",
        "腰のだるさ",
        "ぎっくり腰",
        "腰痛もち",
        "ようつう",
    ),
    ("頭痛", "头疼", "头疼脑热", "頭が痛い", "頭が痛む", "頭の痛み", "頭痛い", "ずつう"),
    ("肩酸", "肩膀酸痛", "肩痛", "肩頸酸痛", "肩颈酸痛", "肩こり", "肩凝り", "肩のこり", "首肩こり"),
    ("颈椎痛", "颈椎病", "颈痛", "頸椎痛", "首の痛み", "首が痛い", "首こり", "首凝り"),
    ("膝盖痛", "膝痛", "膝关节痛", "膝盖", "膝蓋", "膝の痛み", "膝が痛い", "ひざ痛", "ひざの痛み"),
    ("关节痛", "関節痛", "関節の痛み", "関節が痛い"),
    ("肌肉酸痛", "肌肉痛", "筋肉痛", "筋肉の痛み", "筋肉が痛い", "筋肉疲労"),
    ("疲劳", "疲労", "疲れ", "疲れた", "だるさ", "倦怠", "倦怠感"),
    ("浮肿", "水肿", "むくみ", "むくむ", "むくんで"),
    ("失眠", "睡不着", "不眠", "眠れない", "不眠症"),
    ("久坐", "坐太久", "座り仕事", "長時間座る", "座りっぱなし"),
    ("久站", "站太久", "立ち仕事", "立ちっぱなし"),
    # Relax / massage / stretch
    ("按摩", "推拿", "マッサージ", "もみほぐし", "もみ"),
    ("放松", "鬆弛", "放松身心", "リラックス", "ほぐし", "ほぐす", "リラックスできる"),
    ("拉伸", "伸展", "拉筋", "ストレッチ", "ストレッチング"),
    ("穴位", "穴道", "ツボ", "つぼ"),
    ("揉捏", "揉按", "もみほぐす", "捏ね"),
    ("震动", "振動", "バイブレーション", "バイブ"),
    ("加热", "热敷", "温热", "溫熱", "ヒーター", "温熱", "ホット"),
    ("冷敷", "冰敷", "冷却", "クール"),
    ("护腰", "护腰带", "腰部支撑", "腰ベルト", "サポートベルト", "腰痛ベルト"),
    ("矫正", "矯正", "姿勢矯正", "姿勢を整える"),
    ("体态", "体姿", "姿勢", "ポスチャー"),
    # Fitness / body shape
    ("减肥", "减脂", "瘦身", "ダイエット", "痩せる", "痩せ", "ボディメイク"),
    ("瘦腰", "瘦小腹", "ウエスト", "ウエストシェイプ"),
    ("美腿", "瘦腿", "美脚", "脚やせ"),
    ("健身", "锻炼", "トレーニング", "フィットネス", "筋トレ", "ワークアウト"),
    ("瑜伽", "ヨガ", "ヨガマット"),
    ("呼啦圈", "呼拉圈", "フラフープ", "フラフープ運動"),
    ("运动", "運動", "スポーツ"),
    ("有氧", "有酸素運動", "エアロ"),
    # Product features
    ("收纳", "收納", "収納", "片付け", "かたづけ", "しまえる"),
    ("折叠", "摺叠", "折疊", "折りたたみ", "折り畳み", "たためる"),
    ("便携", "攜帶", "携帯", "持ち運び", "コンパクト", "携帯しやすい", "持ち歩き"),
    ("静音", "靜音", "サイレント", "静かな", "静かに", "騒音が少ない"),
    ("防水", "撥水", "撥水加工", "ウォータープルーフ"),
    ("防滑", "すべりにくい", "滑りにくい", "滑らない"),
    ("充电", "充電", "チャージ", "USB充電", "充てん"),
    ("无线", "無線", "ワイヤレス", "コードレス"),
    ("有线", "有線", "コード付き"),
    ("轻便", "輕量", "軽量", "軽い", "軽くて"),
    ("耐用", "耐久", "丈夫", "長持ち"),
    ("舒适", "舒適", "快適", "心地よい", "快適な"),
    ("柔软", "柔軟", "柔らかい", "やわらかい"),
    ("坚固", "堅固", "頑丈", "しっかり"),
    ("调节", "調節", "調整できる", "調整可能"),
    ("自动", "オート", "自動"),
    ("手动", "手動", "マニュアル"),
    ("智能", "スマート", "インテリジェント"),
    ("多功能", "多機能", "マルチ"),
    ("材质", "材質", "素材", "材料"),
    ("质量", "品質", "質がいい", "高品質"),
    ("效果", "効果", "効き目", "実感"),
    ("安全", "安心", "セーフティー"),
    ("简单", "簡単", "カンタン", "使いやすい", "简易"),
    ("轻松", "手軽", "ラク", "らくらく", "手軽に"),
    ("快速", "スピード", "すぐに", "早い"),
    ("省空间", "节省空间", "省スペース", "場所を取らない"),
    ("大容量", "容量が大きい", "たっぷり入る"),
    ("可拆卸", "拆洗", "取り外し", "取り外し可能"),
    ("可水洗", "机洗", "洗える", "洗濯機"),
    ("透气", "通気", "通気性"),
    ("保暖", "保温", "暖かい", "あったかい"),
    ("降温", "冷却", "涼しい"),
    # Home / scene
    ("沙发", "沙發", "ソファ", "ソファー", "sofa"),
    ("床上", "床用", "ベッド", "ベッドの上", "ベッドサイド"),
    ("办公室", "辦公", "デスクワーク", "オフィス", "職場"),
    ("家里", "家用", "家庭用", "自宅", "おうち", "家で"),
    ("厨房", "廚房", "キッチン"),
    ("浴室", "卫生间", "バスルーム", "お風呂", "洗面所"),
    ("客厅", "リビング", "居間"),
    ("卧室", "臥室", "寝室", "ベッドルーム"),
    ("旅行", "出行", "トラベル", "旅先", "出張"),
    ("户外", "戶外", "アウトドア", "屋外"),
    ("车载", "車用", "車載", "ドライブ", "車内"),
    ("通勤", "通学", "通勤通学"),
    ("夜间", "晚上", "ナイト", "夜", "寝る前"),
    ("早晨", "早上", "朝", "モーニング"),
    ("每天", "每日", "毎日", "日常", "毎日使える"),
    # Ecommerce / CTA
    ("优惠", "折扣", "セール", "割引", "お買い得", "特価"),
    ("包邮", "免运费", "送料無料", "送料込"),
    ("限时", "限時", "期間限定", "今だけ"),
    ("下单", "购买", "注文", "購入", "カートに入れる"),
    ("礼物", "礼品", "贈品", "ギフト", "プレゼント", "贈り物"),
    ("新品", "新款", "新商品", "新発売", "ニュー"),
    ("爆款", "热销", "人気", "売れ筋", "人気商品"),
    ("正品", "官方", "公式", "正規", "正規品"),
    ("库存", "在庫", "残りわずか"),
    ("评价", "口碑", "レビュー", "口コミ", "高評価"),
    ("使用方法", "用法", "使い方", "使用説明", "使いかた"),
    ("开箱体验", "開封", "開梱", "開封レビュー"),  # not the shot-type tag「开箱」alone
    ("对比", "比較", "ビフォーアフター", "beforeafter"),
    ("推荐", "おすすめ", "オススメ", "推薦"),
    ("值得买", "买得值", "買う価値", "買い得"),
    # Product categories often used as labels
    ("枕头", "枕", "まくら", "ピロー"),
    ("坐垫", "座椅垫", "座布団", "クッション", "シートクッション"),
    ("筋膜枪", "筋膜", "ガン", "ファシアガン", "マッサージガン"),
    ("按摩仪", "按摩器", "マッサージ器", "マッサージ機"),
    ("瑜伽垫", "ヨガマット"),
    ("拉力器", "弹力带", "チューブ", "トレーニングチューブ"),
    ("泡沫轴", "筋膜轴", "フォームローラー"),
    ("护膝", "膝サポーター", "ニーパッド"),
    ("体重秤", "体脂秤", "体重計", "体組成計"),
    ("电动牙刷", "電動歯ブラシ", "歯ブラシ"),
    ("吹风机", "ドライヤー"),
    ("吸尘器", "掃除機"),
    ("加湿器", "加湿器", "加湿"),
    ("空气净化器", "空気清浄機"),
    ("风扇", "扇風機", "ファン"),
    ("灯光", "照明", "ライト", "ランプ"),
    ("收纳盒", "收纳箱", "収納ボックス", "収納ケース"),
    ("衣架", "ハンガー"),
    ("桌面", "デスク", "テーブル"),
    ("儿童", "小孩", "子供", "キッズ", "ベビー"),
    ("宠物", "ペット", "犬猫"),
    ("男女通用", "兼用", "ユニセックス"),
    ("孕妇", "マタニティ", "妊婦"),
    ("老人", "高齢者", "シニア"),
)


def _cluster_terms(cluster: tuple[str, ...]) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for raw in cluster:
        for form in (raw, _norm(raw), _apply_variants(_norm(raw)), _compress(raw)):
            form = (form or "").strip()
            if len(form) < 2 or form in seen:
                continue
            seen.add(form)
            terms.append(form)
    return terms


@lru_cache(maxsize=1)
def _term_to_concepts() -> dict[str, frozenset[str]]:
    mapping: dict[str, set[str]] = {}
    for idx, cluster in enumerate(_CLUSTERS):
        cid = f"c{idx}"
        for term in _cluster_terms(cluster):
            mapping.setdefault(term, set()).add(cid)
    return {k: frozenset(v) for k, v in mapping.items()}


@lru_cache(maxsize=1)
def _concept_forms() -> dict[str, tuple[str, ...]]:
    out: dict[str, tuple[str, ...]] = {}
    for idx, cluster in enumerate(_CLUSTERS):
        out[f"c{idx}"] = tuple(_cluster_terms(cluster))
    return out


def _ngrams(text: str, min_len: int = 2, max_len: int = 10) -> list[str]:
    if not text:
        return []
    n = len(text)
    grams: list[str] = []
    seen: set[str] = set()
    for size in range(min(max_len, n), min_len - 1, -1):
        for i in range(0, n - size + 1):
            g = text[i : i + size]
            if g not in seen:
                seen.add(g)
                grams.append(g)
    return grams


def concepts_for(text: str) -> set[str]:
    """Concept ids for a tag/token, including substantial listed subphrases."""
    index = _term_to_concepts()
    forms = {text, _norm(text), _apply_variants(_norm(text)), _compress(text)}
    found: set[str] = set()
    for form in forms:
        if form in index:
            found.update(index[form])
    # Subphrases of a longer unlisted label (e.g. 「人物感到腰酸背痛」).
    compressed = _compress(text)
    if len(compressed) >= 3:
        for gram in _ngrams(compressed, 2, min(8, len(compressed))):
            if gram in index and (len(gram) >= 3 or len(gram) * 2 >= len(compressed)):
                found.update(index[gram])
    return found


def _surface_score(gram: str) -> tuple[int, int]:
    """Prefer complete words (痛み) over mid-particle slices; then shorter spans."""
    bonus = 0
    if gram.endswith(("痛み", "痛い", "痛む", "だるさ", "こり", "疲れ", "むくみ")):
        bonus += 4
    if gram and gram[-1] in "のがをにはもでへとや":
        bonus -= 5
    return (bonus, -len(gram))


def _surface_hit(form: str, original: str, compressed: str) -> str:
    """Return a tight original span that matches a listed/pivoted form."""
    if not form:
        return ""
    if form in original:
        return form
    core = _compress(form)
    if not core or core not in compressed:
        return ""
    max_len = min(len(original), max(len(core) + 6, len(form)))
    found: list[str] = []
    for size in range(len(core), max_len + 1):
        for i in range(0, len(original) - size + 1):
            gram = original[i : i + size]
            if _compress(gram) == core:
                found.append(gram)
    if found:
        return max(found, key=_surface_score)
    return form if form in compressed else ""


def _content_kanji(text: str) -> str:
    chars = []
    for ch in _apply_variants(_norm(text)):
        if _KANJI_CHAR.fullmatch(ch) and ch not in _GENERIC_KANJI:
            chars.append(ch)
    return "".join(chars)


def _ordered_subset(short: str, long: str) -> bool:
    """True if every char of short appears in order inside long."""
    if not short:
        return False
    i = 0
    for ch in long:
        if i < len(short) and ch == short[i]:
            i += 1
    return i == len(short)


def _fuzzy_related(token: str, window: str) -> bool:
    """Near-meaning for unlisted pairs, using stems / shared content kanji."""
    a = _compress(token)
    b = _compress(window)
    if len(a) < 2 or len(b) < 2:
        return False
    if a == b or a in b or b in a:
        # Containment after variant/particle fold. Require the shorter side
        # to be at least 2 chars so single leftover letters cannot fire.
        return True
    ka, kb = _content_kanji(a), _content_kanji(b)
    if len(ka) >= 2 and len(kb) >= 1:
        shorter, longer = (ka, kb) if len(ka) <= len(kb) else (kb, ka)
        if len(shorter) >= 2 and _ordered_subset(shorter, longer):
            return True
    return False


@dataclass(frozen=True)
class Alignment:
    kind: str  # "tr" | "fuzzy"
    token: str
    matched: str


def find_alignment(token: str, text: str) -> Alignment | None:
    """Best translation or near-meaning alignment of token against copy text.

    Returns None when only an exact raw substring would apply; the matcher
    handles those itself so existing scores and reason strings stay stable.
    """
    if not token or not text:
        return None
    original = _norm(text)
    compressed = _compress(text)
    token_n = _norm(token)
    token_c = _compress(token)
    if not original and not compressed:
        return None

    # Already an exact / substantial raw substring: leave it to the matcher.
    if token_n and token_n in original:
        return None

    forms_index = _concept_forms()

    concepts = concepts_for(token)
    if concepts:
        forms: list[str] = []
        seen_forms: set[str] = set()
        for cid in concepts:
            for form in forms_index.get(cid, ()):
                if form not in seen_forms:
                    seen_forms.add(form)
                    forms.append(form)
        # Prefer listed forms that appear verbatim in the copy. This avoids
        # false prefixes after grammar compression (腰痛い vs 腰痛いませんか).
        variant_orig = _apply_variants(original)
        verbatim = [form for form in forms if form in original or form in variant_orig]
        verbatim = [form for form in verbatim if form not in {token_n}]
        if verbatim:
            return Alignment("tr", token, max(verbatim, key=len))
        recovered: list[str] = []
        for form in forms:
            if form in {token_n}:
                continue
            hit = _surface_hit(form, original, compressed)
            if hit and hit != token_n:
                recovered.append(hit)
        if recovered:
            return Alignment("tr", token, max(recovered, key=_surface_score))

    # Variant / compressed form of the token appears in the copy.
    if token_c and token_c not in {token_n, ""} and token_c in compressed:
        hit = _surface_hit(token_c, original, compressed)
        if hit and hit != token_n:
            return Alignment("tr", token, hit)

    # General fuzzy layer: shortest related core in the compressed copy,
    # then recover a short original surface (e.g. 膝の痛み, not the whole clause).
    best_core = ""
    if compressed:
        for size in range(2, min(8, len(compressed)) + 1):
            for i in range(0, len(compressed) - size + 1):
                window = compressed[i : i + size]
                if _fuzzy_related(token, window):
                    best_core = window
                    break
            if best_core:
                break
    if best_core:
        hit = _surface_hit(best_core, original, compressed) or best_core
        return Alignment("fuzzy", token, hit)
    return None


def is_translation_or_near(token: str, text: str) -> bool:
    return find_alignment(token, text) is not None
