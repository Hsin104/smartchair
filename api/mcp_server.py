"""
Physio Agent MCP Server — 獨立、長駐的 MCP 工具服務。

執行方式：
    python manage.py mcp_server

透過 Streamable HTTP 監聽 settings.MCP_SERVER_HOST:MCP_SERVER_PORT，
供 api/physio_agent.py（MCP Client + ReAct 迴圈）連線呼叫。

暴露 5 個工具：
    search_knowledge_base — RAG 知識庫查詢（FAISS + OpenAI Embedding）
    get_posture_history   — 個人化背景查詢（身高體重/BMI、坐姿歷史、7天壞坐姿統計、目前提醒設定）
    web_search            — 網路搜尋補充查詢（Tavily API）
    update_chair_profile  — 調整個人化提醒設定（久坐分鐘、壞坐姿秒數、靈敏度），範圍由程式檢查
    reset_chair_profile   — 恢復預設提醒設定

震動馬達的觸發仍由椅子自行判斷（離線也能用），Agent 不直接讓馬達震動；
Agent 能做的是調整「椅子何時提醒」的參數，隨入座的中立點一起送給椅子（api/chair_profile.py）。
user_id 由 physio_agent 依提問者帶入並覆蓋 LLM 填的值，Agent 只能查詢、調整提問者本人的資料。
"""

import asyncio
import logging
import threading
from collections import Counter
from pathlib import Path

from django.conf import settings
from django.utils import timezone
from datetime import timedelta
from asgiref.sync import sync_to_async
from mcp.server.fastmcp import FastMCP

logger = logging.getLogger(__name__)

BASE_DIR  = Path(__file__).resolve().parent.parent
KB_DIR    = BASE_DIR / 'knowledge_base'
FAISS_DIR = Path.home() / 'smartchair_faiss'  # 避免路徑含中文導致 FAISS C++ 函式庫失敗

POSTURE_DISPLAY = {
    'normal':    '標準坐姿',
    'left':      '身體左傾',
    'right':     '身體右傾',
    'forward':   '頭部前傾（烏龜頸）',
    'recline':   '過度後仰',
    'sedentary': '久坐未動',
    'empty':     '無人就坐',
}

mcp = FastMCP(
    name='SmartChairPhysioTools',
    host='0.0.0.0',
    port=getattr(settings, 'MCP_SERVER_PORT', 8010),
)

_retriever = None
_retriever_lock = threading.Lock()   # 背景預載與第一次查詢可能同時進來，只載入一次
EMBEDDING_MODEL = 'text-embedding-3-small'
EMBEDDING_DIM = 1536                  # text-embedding-3-small 的固定維度（換模型要一起改）
EMBEDDING_TIMEOUT_SECONDS = 30        # 網路卡住時明確失敗，不要一直等


def _build_retriever():
    """載入外部知識庫並建立 FAISS 向量庫（首次建立後持久化至磁碟）。"""
    global _retriever
    if _retriever is not None:
        return _retriever
    with _retriever_lock:
        if _retriever is None:
            _retriever = _load_retriever()
    return _retriever


def _load_retriever():
    from langchain_community.document_loaders import DirectoryLoader, TextLoader
    from langchain_text_splitters import RecursiveCharacterTextSplitter
    from langchain_community.vectorstores import FAISS
    from langchain_openai import OpenAIEmbeddings

    api_key = getattr(settings, 'OPENAI_API_KEY', '')
    if not api_key:
        raise ValueError('未設定 OPENAI_API_KEY，請確認 .env 檔案')
    embeddings = OpenAIEmbeddings(
        model=EMBEDDING_MODEL,
        api_key=api_key,
        timeout=EMBEDDING_TIMEOUT_SECONDS,
        max_retries=1,
    )

    vs = None
    if (FAISS_DIR / 'index.faiss').exists():
        logger.info('[MCP] 從磁碟載入 FAISS 向量庫...')
        vs = FAISS.load_local(
            str(FAISS_DIR), embeddings,
            allow_dangerous_deserialization=True,
        )
        # 舊 volume 可能還留著換 embedding 模型前建的索引（例如 Gemini 時期），維度對不上時 FAISS
        # 查詢只會丟出沒有訊息的 AssertionError，工具回傳空白錯誤很難排查，所以載入時先比對維度，
        # 不符就捨棄舊索引重建。維度用模型的固定值比對，不另外呼叫 OpenAI（12/07 主機網路慢時，
        # 這次呼叫卡住 90 秒以上，連帶讓健康檢查失敗、mcp 被重啟）
        if vs.index.d != EMBEDDING_DIM:
            logger.warning(f'[MCP] FAISS 索引維度 {vs.index.d} 與目前 embedding 模型 {EMBEDDING_DIM} 不符，重建索引')
            vs = None

    if vs is None:
        logger.info('[MCP] 讀取外部知識庫並建立 FAISS...')
        loader = DirectoryLoader(
            str(KB_DIR), glob='*.txt',
            loader_cls=TextLoader,
            loader_kwargs={'encoding': 'utf-8'},
        )
        docs = loader.load()
        # 排除純參考文獻清單（只有作者/期刊/URL，無實際建議內容，會稀釋檢索品質）
        docs = [d for d in docs if not Path(d.metadata.get('source', '')).stem == '參考資料']
        # 每份文獻最後的「參考文獻」段只有書目，Agent 引用時只寫檔名用不到；切掉它可少索引無用段落，
        # 也避免它被查到、佔用每次回傳的 Token（書目完整保留在原檔與 參考資料.txt）
        for d in docs:
            d.page_content = d.page_content.split('\n參考文獻：')[0].rstrip()
        # chunk_size 拉大到可涵蓋知識庫文件的完整小節（原 400 常把「立即改善動作」清單從中切斷）
        splitter = RecursiveCharacterTextSplitter(chunk_size=700, chunk_overlap=100)
        split_docs = splitter.split_documents(docs)
        # 曾嘗試在每段前加「檔名＋主題」標頭來修正右傾查錯成左傾，但實測無效（right.txt 仍排不進前 4），
        # 反而讓只有書目的「參考文獻」段落也帶上主題、排名擠過「立即改善動作」段落，已移除；
        # 右傾問題改由 search_knowledge_base 的關鍵字導向解決（見 POSTURE_KEYWORD_SOURCES）
        vs = FAISS.from_documents(split_docs, embeddings)
        FAISS_DIR.mkdir(parents=True, exist_ok=True)
        vs.save_local(str(FAISS_DIR))
        logger.info(f'[MCP] FAISS 已儲存至磁碟：{FAISS_DIR}')

    # lambda_mult 預設 0.5 時多樣性權重太高：知識庫擴充到 21 份後，相似度排第 4、第 6 的對應文獻
    # 會被排第 9 的無關文獻擠掉（查「站立工作時間建議」拿不到 sit_stand_desk.txt）。調到 0.8 以相關性為主，
    # 仍避免 4 段全來自同一份文獻。以評測記錄的查詢重放比較：0.5 時 144 次中漏 5 次，0.8 時全中
    return vs.as_retriever(
        search_type='mmr', search_kwargs={'k': 4, 'fetch_k': 10, 'lambda_mult': 0.8})


def preload_retriever():
    """mcp 啟動時在背景執行緒先載入索引（只讀磁碟、不呼叫 OpenAI），第一位使用者不用等載入。"""
    def _run():
        if not (FAISS_DIR / 'index.faiss').exists():
            return      # 沒有索引時要呼叫 OpenAI 重建，留給第一次查詢時再做
        try:
            _build_retriever()
            logger.info('[MCP] FAISS 向量庫已預先載入')
        except Exception:
            logger.exception('[MCP] 預先載入 FAISS 失敗，第一次查詢時會再試')
    threading.Thread(target=_run, name='faiss-preload', daemon=True).start()


# ── MCP Tools ─────────────────────────────────────────────────────────────────

# 坐姿名稱 → 對應的坐姿文獻（一對一）。查詢明確提到某個坐姿時，保證該文獻一定在結果裡。
# 原因：中文 embedding 幾乎分不出「左傾／右傾」，right.txt 內文又大量出現「左」（加強左側核心、改左手用滑鼠），
# 防幻覺評測發現查「身體右傾」時 right.txt 常排不進前 4 名、改查到 left.txt，會給出方向相反的伸展建議。
POSTURE_KEYWORD_SOURCES = [
    (('右傾',), 'right.txt'),
    (('左傾',), 'left.txt'),
    (('前傾', '烏龜頸'), 'forward.txt'),
    (('後仰',), 'recline.txt'),
    (('久坐',), 'sedentary.txt'),
    (('標準坐姿', '正確坐姿'), 'normal.txt'),
]
# 主題關鍵字 → 對應的主題文獻。知識庫擴充到 21 份後，主題文獻也出現同樣的問題：
# 查「手腕伸展運動」拿到下肢伸展、肩頸、通用伸展三份，就是沒有 wrist_rsi.txt，Agent 查不到就自己編動作。
TOPIC_KEYWORD_SOURCES = [
    (('手腕', '滑鼠', '鍵盤', '腕隧道'), 'wrist_rsi.txt'),
    (('手腕', '手指', '前臂'), 'wrist_hand_stretching.txt'),
    (('臀', '屁股', '梨狀'), 'glute_hip_stretching.txt'),
    (('站立辦公', '站著', '站立工作', '升降桌', '坐站'), 'sit_stand_desk.txt'),
    (('眼睛', '藍光', '20-20-20'), 'eye_strain.txt'),
    (('核心',), 'core_stability.txt'),
    (('下背', '腰痛', '護具'), 'low_back_pain.txt'),
    (('髖',), 'hip_mobility.txt'),
    (('肩頸', '肩胛', '脖子', '頸部'), 'neck_shoulder.txt'),
    (('小腿', '腿後', '腳踝', '下肢'), 'lower_limb_stretching.txt'),
    (('座深', '扶手', '腰靠', '椅背'), 'chair_adjustment.txt'),
    (('呼吸', '胸椎'), 'thoracic_breathing.txt'),
    (('瑜伽',), 'office_yoga.txt'),
    (('震動', '穿戴'), 'smart_wearable_feedback.txt'),
    (('螢幕', '桌面'), 'desk_ergonomics.txt'),
    (('休息', '起身'), 'microbreak_guidelines.txt'),
]
# 11/19 為了 Token 用量收緊：原本最多補 3 份 × 2 段，加上語意檢索 4 段，一次可回傳 10 段（約 3,500 tokens），
# 而且 ReAct 之後每一輪都會重送。改成每份只補 1 段、最多 2 份，總段數上限 5 段
_PINNED_CHUNKS = 1      # 每個被點名的文獻補進幾段
_MAX_PINNED_FILES = 2   # 一次查詢最多補幾份
_MAX_RESULT_CHUNKS = 5  # 補進的段落優先，語意檢索結果從排名最後的開始捨棄


def _keyword_pinned_docs(query: str, vs, docs: list) -> list:
    """關鍵字導向＋語意檢索：把查詢點名、但語意檢索沒找到的文獻補到最前面（坐姿文獻優先於主題文獻）。"""
    have = {Path(d.metadata.get('source', '')).name for d in docs}
    missing = [fname for keywords, fname in POSTURE_KEYWORD_SOURCES + TOPIC_KEYWORD_SOURCES
               if fname not in have and any(k in query for k in keywords)]
    pinned = []
    for fname in missing[:_MAX_PINNED_FILES]:
        pinned += vs.similarity_search(
            query, k=_PINNED_CHUNKS, fetch_k=100,
            filter=lambda md, f=fname: Path(md.get('source', '')).name == f,
        )
    return (pinned + docs)[:_MAX_RESULT_CHUNKS]


@mcp.tool()
async def search_knowledge_base(query: str) -> str:
    """從外部醫學文獻知識庫搜尋坐姿、物理治療相關資訊。回答任何建議前必須先呼叫此工具。"""
    # 查詢要呼叫 OpenAI embedding，放到背景執行緒做：等網路時 mcp 仍能回應健康檢查與其他請求
    return await asyncio.to_thread(_search_knowledge_base, query)


def _search_knowledge_base(query: str) -> str:
    retriever = _build_retriever()
    docs = _keyword_pinned_docs(query, retriever.vectorstore, retriever.invoke(query))
    if not docs:
        return (
            '【知識庫查詢結果：無相關文獻】\n'
            '若問題仍屬「辦公室人體工學／坐姿」範疇，可嘗試呼叫 web_search 補充查詢；\n'
            '否則請直接回覆：「根據目前知識庫，我無法回答此問題，建議諮詢專業醫師或物理治療師。」'
        )
    parts = []
    for i, d in enumerate(docs, 1):
        filename = Path(d.metadata.get('source', '')).stem
        parts.append(f'[文獻{i}｜來源：{filename}.txt]\n{d.page_content}')
    return (
        '【知識庫查詢結果｜請嚴格依此內容回答，不可補充知識庫以外的資訊】\n\n'
        + '\n\n---\n\n'.join(parts)
    )


@mcp.tool()
async def get_posture_history(user_id: int) -> str:
    """
    查詢指定使用者的個人化背景資料，用於提供更貼合個人的建議：
    - 身高體重（BMI）：體型差異會影響人體工學建議的施力與角度
    - 最近 5 筆坐姿紀錄：用於判斷是否持續不良或已有改善
    - 近 7 天壞坐姿統計：用於判斷哪種坐姿問題最頻繁，建議應優先處理
    """
    return await sync_to_async(_get_posture_history_sync)(user_id)


def _get_posture_history_sync(user_id: int) -> str:
    """MCP Server 跑在 async event loop 裡，Django ORM 是 async-unsafe，需透過 sync_to_async 呼叫此函式。"""
    from .models import PostureRecord, User

    parts = []

    # ── 身高體重 ──
    try:
        user = User.objects.get(id=user_id)
        if user.height and user.weight:
            bmi = round(user.weight / ((user.height / 100) ** 2), 1)
            parts.append(f'使用者身高 {user.height:.0f}cm、體重 {user.weight:.0f}kg（BMI {bmi}）。')
        else:
            parts.append('使用者尚未填寫身高體重。')
    except User.DoesNotExist:
        parts.append('查無此使用者。')

    # ── 最近 5 筆坐姿紀錄（趨勢判斷）──
    recent = PostureRecord.objects.filter(user_id=user_id).order_by('-timestamp')[:5]
    if recent.exists():
        # 資料庫存 UTC，要先轉成台北時間（settings.TIME_ZONE）再顯示，否則 20:08 會顯示成 12:08
        lines = [f'- {timezone.localtime(r.timestamp).strftime("%m/%d %H:%M")} → {r.posture}' for r in recent]
        parts.append('最近 5 筆坐姿紀錄：\n' + '\n'.join(lines))
    else:
        parts.append('沒有近期坐姿紀錄。')

    # ── 近 7 天壞坐姿統計（頻率判斷）──
    cutoff = timezone.now() - timedelta(days=7)
    week_records = PostureRecord.objects.filter(
        user_id=user_id, timestamp__gte=cutoff,
    ).exclude(posture__in=['normal', 'empty'])
    total = week_records.count()
    if total:
        counts = Counter(week_records.values_list('posture', flat=True))
        stat_lines = [
            f'- {POSTURE_DISPLAY.get(p, p)}：{c} 次（{round(c / total * 100)}%）'
            for p, c in counts.most_common()
        ]
        parts.append(f'近 7 天壞坐姿統計（共 {total} 筆）：\n' + '\n'.join(stat_lines))
    else:
        parts.append('近 7 天無不良坐姿紀錄。')

    from .chair_profile import current, describe
    parts.append(f'目前提醒設定：{describe(current(user_id))}。')

    return '\n\n'.join(parts)


@mcp.tool()
async def update_chair_profile(user_id: int, reason: str, sitting_limit_min: int | None = None,
                               alert_delay_sec: int | None = None, sensitivity_pct: int | None = None) -> str:
    """
    調整使用者的個人化提醒設定，入座中會立即送到椅子（沒給的項目維持原值）：
    - sitting_limit_min：久坐幾分鐘提醒起身，20～60（預設 30）
    - alert_delay_sec：壞坐姿持續幾秒才震動，5～30（預設 10）
    - sensitivity_pct：坐姿判斷靈敏度，-30～+30（預設 0；正值較敏感、較早判定為壞坐姿）
    reason 必填，寫依據的坐姿紀錄（例如「近 7 天久坐未動佔 40%」）。超出範圍會被拒絕，不會送給椅子。
    """
    return await sync_to_async(_update_chair_profile_sync)(
        user_id, reason, sitting_limit_min, alert_delay_sec, sensitivity_pct)


def _update_chair_profile_sync(user_id, reason, sitting_limit_min, alert_delay_sec, sensitivity_pct) -> str:
    from . import chair_profile
    from .models import User

    user = User.objects.filter(id=user_id).first()
    if user is None:
        return '錯誤：查無此使用者，未調整'
    if not (reason or '').strip():
        return '錯誤：必須說明調整理由（依據哪些坐姿紀錄），未調整'
    values, errors = chair_profile.validate(sitting_limit_min, alert_delay_sec, sensitivity_pct)
    if errors:
        return '錯誤：' + '；'.join(errors) + '。未調整任何設定'
    if not values:
        return '錯誤：沒有指定要調整的項目，未調整'
    before, after, sent = chair_profile.apply(user, values, reason.strip())
    return _profile_result(before, after, sent)


@mcp.tool()
async def reset_chair_profile(user_id: int) -> str:
    """把使用者的個人化提醒設定恢復預設值（久坐 30 分鐘、10 秒、靈敏度 0），使用者要求恢復預設時使用。"""
    return await sync_to_async(_reset_chair_profile_sync)(user_id)


def _reset_chair_profile_sync(user_id) -> str:
    from . import chair_profile
    from .models import User

    user = User.objects.filter(id=user_id).first()
    if user is None:
        return '錯誤：查無此使用者，未調整'
    before, after, sent = chair_profile.reset(user)
    return _profile_result(before, after, sent)


def _profile_result(before: dict, after: dict, sent: bool) -> str:
    from .chair_profile import describe
    where = '已送到使用者正在坐的椅子' if sent else '使用者目前未入座，下次入座時送到椅子'
    return f'已調整。調整前：{describe(before)}。調整後：{describe(after)}。{where}。'


@mcp.tool()
def web_search(query: str) -> str:
    """
    網路搜尋補充查詢，僅在 search_knowledge_base 查無相關文獻、
    但問題仍屬「辦公室人體工學／坐姿」範疇時才可呼叫。
    嚴禁用於藥物、手術、疾病診斷等超出知識庫範疇的問題（該類問題應直接拒答，而非改用網路搜尋）。
    """
    api_key = getattr(settings, 'TAVILY_API_KEY', '')
    if not api_key:
        return '【網路搜尋暫時無法使用：未設定 TAVILY_API_KEY】請僅依知識庫內容回答，或告知使用者無法回答此問題。'

    try:
        from tavily import TavilyClient
        client = TavilyClient(api_key=api_key)
        result = client.search(query, max_results=3)
    except Exception as e:
        logger.warning(f'[MCP] Tavily 搜尋失敗：{e}')
        return f'【網路搜尋失敗：{e}】請僅依知識庫內容回答，或告知使用者無法回答此問題。'

    hits = result.get('results', [])
    if not hits:
        return '【網路搜尋結果：無相關資訊】'

    parts = [
        f'[網路來源{i}｜{h.get("title", "")}｜{h.get("url", "")}]\n{h.get("content", "")}'
        for i, h in enumerate(hits, 1)
    ]
    return (
        '【網路搜尋結果｜僅可作為知識庫的補充說明，仍須遵守防幻覺與知識邊界規則】\n\n'
        + '\n\n---\n\n'.join(parts)
    )
