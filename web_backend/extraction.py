from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict, deque
from concurrent.futures import Future
from pathlib import Path
from typing import Any, Callable, NamedTuple

from .store import ScanStore
from .model_settings import CONCURRENCY, get_enabled_proxy_url
from .page1_layout import PIPELINE_STOPPING, crop_page1_metadata
from .logging_config import logger
from .metrics import (
    EXTRACTION_ACTIVE, EXTRACTION_DURATION, EXTRACTION_QUEUED,
    EXTRACTION_TOTAL, MODEL_ACTIVE, MODEL_DURATION, MODEL_REQUESTS,
)


DEFAULT_ENDPOINT = ""
DEFAULT_MODEL = ""
FIELDS = {
    "fai", "spc", "description", "nominal", "usl", "lsl",
    "hundred_percent", "dc", "points",
}
PROMPT_VERSION = "inspection-crop-v8-spc-letters"
MANUAL_PROMPT_VERSION = "inspection-manual-unmarked-v2-spc-letters"
PAGE1_METADATA_PROMPT_VERSION = "page1-metadata-v2-revision-rows"
SPC_CODE_RE = re.compile(r"^[A-Za-z]{1,3}$")
_RESERVED_SPC_TOKENS = {"FAI", "SPC"}
_REVISION_MODULE_KEYWORDS = ("修订", "修訂", "revision")
_TITLE_BLOCK_MODULE_KEYWORDS = ("标题栏", "標題欄", "title block", "apple")

PAGE1_METADATA_SYSTEM_PROMPT = """从机械工程图纸第 1 页的局部截图（修订记录表、图纸标题栏）中提取 4 个字段，只输出一个 JSON 对象，不要 Markdown 或多余文字：
{"project": null, "revision": null, "author": null, "date": null}

规则：
- project：取标题栏 TITLE 栏位的完整图纸标题原文（多行用空格合并，不含 "TITLE" 标签和图号 DRAWING NUMBER）。
- revision：优先取标题栏 REV. 的当前版本号，保留原样和前导零（如 "B"、"01"）。缺少标题栏时，仅在修订表可明确判断当前版本时填写。
- 先在修订记录表的 REV 列匹配当前版本，再沿该记录的上下分隔线核对整行。一个单元格可跨多行文字，即使没有 AUTHOR、DATE 独立表头，署名和日期也可能在 DESCRIPTION OF REVISION 单元格内说明文字的右下方。不得按日期大小选版本，禁止跨记录取值。无法匹配时 author、date 均填 null。
- author：仅取该记录内的修订人完整署名，保留下划线、空格等原文；不要填标题栏的 DRAFTER/DESIGNER。
- date：仅取该记录内的修订日期，严格保留原文格式（如 "05/19/25"）；不要填标题栏的制图日期。
- 任意字段找不到、缺少对应截图或无法确定时填 null，严禁猜测或跨行拼接。"""

PAGE1_METADATA_USER_PROMPT = "请结合以下截图提取 project、revision、author、date。"

_INTRO = """你是机械工程图纸检验记录的视觉字段抽取器。只根据用户提供的这张检验截图识别字段，不推测图片中没有明确显示的内容。

必须只输出一个合法 JSON 对象，不要 Markdown、代码围栏、解释或额外字段。格式："""
_FIELD_FORMAT = """fields 可包含以下任意键：fai、spc、description、nominal、usl、lsl、hundred_percent、dc、points；这些字段都是可选的，并非每张截图都会出现。没有证据的字段可以省略，也可以返回 value=null、status=not_found。每个实际返回的字段使用 value、status、evidence、confidence。value 仅为可见原文字符串或 null；status 只能是 found、not_found、unreadable、ambiguous；confidence 为 0 到 1。"""
_FIELD_RULES = """字段定义：
- fai：与该检验要求关联的 FAI 编号/标记。
- spc：先在{target} 旁寻找同组的 SPC 标记，填写其中代码。仅在关联关系明确时填写。SPC 尺寸号严格为 1～3 位纯大写英文字母（第一轮 A–Z，第二轮 AA–ZZ 如 AA、AB…ZZ，第三轮 AAA–ZZZ），绝不会出现数字（0–9）。若看到形似数字的字形（如 1/0/5/2/8），严禁输出数字，须结合字形仔细辨认对应字母（如 I/O/S/Z/B 等）；确实模糊无法辨认具体字母时标为 unreadable，不得猜测。不要把“SPC”标签本身、数字编号或几何公差框中的基准字母误填为 spc。
- description：只填写与检验项关联的独立文字说明、特征名称或检验指令。单独的尺寸标注（例如“0.88 ±0.10”）属于 nominal/usl/lsl，不能复制到 description；没有独立文字说明时留空/ not_found。
- nominal：{current} 对应的普通尺寸标注中的名义值/基本值。例如“0.88 ±0.10”中的 nominal 是“0.88”。单独矩形框包围的基本尺寸（例如方框内 2.956），确认属于{current} 时填写 nominal="2.956"；方框本身不提供上、下偏差。不要将几何公差框中的公差值填入 nominal。
- usl、lsl：普通尺寸公差填写相对于 nominal 的有符号偏差，不填写计算后的绝对边界。对于“0.88 ±0.10”，必须输出 usl="+0.10"、lsl="-0.10"；严禁计算或输出“0.98”和“0.78”。对于“0.88 +0.05/-0.02”，必须分别原样输出 usl="+0.05"、lsl="-0.02"。只有单侧公差时，只填写图上明确给出的那一侧，另一侧为 not_found。若图纸直接标出明确的上/下偏差，按其上、下方向保留符号；不得把偏差加减到 nominal 上换算绝对极限值。只有无法辨认正负方向时才标为 ambiguous/unreadable，不得静默丢弃符号或把同一个无符号值同时填入 USL 和 LSL。
- 几何公差特殊规则：如果{target} 对应的是带几何公差符号的分格公差框，无论是轮廓度、位置度、平面度等符号，都把该框中对应的公差数值原样填入 usl，即使没有 nominal 或数值没有正号；例如 [轮廓度符号 | 0.25 | B | C] 填 usl="0.25"，lsl 留空/not_found。B、C 等基准字母及几何公差符号不是数值，不要填入 nominal、usl 或 lsl。不要把几何公差值填入 nominal。公差框含多行或多个公差值时，只有能确认{current} 对应哪一个值才填写；否则标为 ambiguous。此规则优先于普通尺寸偏差规则。
- hundred_percent：明确的 100% 检验标记或文字。
- dc：明确的 DC 标记。
- points：明确属于{current} 的测量点/位置编号或范围，保留原文；例如对应公差框下方的 C↔D。"""
_KEY_RULES = """关键规则：不要为了满足字段清单而虚构占位值（尤其 DC 可能不存在），也不要从常识推测或把表格上下文当成图片证据；无证据时省略或标 not_found，不可辨认标 unreadable，无法确认归属{current} 标 ambiguous。SPC 尺寸号只能是 1～3 位纯大写英文字母（A–Z、AA–ZZ、AAA–ZZZ），绝不含数字，禁止把形近字母误输出为数字。普通尺寸公差栏严格记录带符号的偏差，绝不计算绝对极限值；几何公差框中的公差数值按特殊规则填入 USL；尺寸数值不能重复塞入 description。只有 status=found 且 value 有直接视觉证据时才给出非空 value，evidence 简短指出图中依据，无证据时为空字符串。"""

_MARKED_EXAMPLES = """示例仅用于说明字段映射，不能当作实际截图的证据或照抄数值：
示例一：红框 FAI 为 9，同组 SPC 为 I，对应普通尺寸为 0.88 ±0.10，没有独立说明文字：
{"fields":{"fai":{"value":"9","status":"found","evidence":"红框 FAI 9","confidence":1.0},"spc":{"value":"I","status":"found","evidence":"FAI 旁 SPC I","confidence":1.0},"description":{"value":null,"status":"not_found","evidence":"","confidence":0.0},"nominal":{"value":"0.88","status":"found","evidence":"尺寸 0.88 ±0.10","confidence":1.0},"usl":{"value":"+0.10","status":"found","evidence":"尺寸 ±0.10 上偏差","confidence":1.0},"lsl":{"value":"-0.10","status":"found","evidence":"尺寸 ±0.10 下偏差","confidence":1.0}}}
示例二：红框 FAI 为 740，附近没有同组 SPC，对应几何公差框为 [轮廓度符号 | 0.25 | B | C]：
{"fields":{"fai":{"value":"740","status":"found","evidence":"红框 FAI 740","confidence":1.0},"spc":{"value":null,"status":"not_found","evidence":"","confidence":0.0},"description":{"value":null,"status":"not_found","evidence":"","confidence":0.0},"nominal":{"value":null,"status":"not_found","evidence":"","confidence":0.0},"usl":{"value":"0.25","status":"found","evidence":"对应轮廓度公差框 0.25","confidence":1.0},"lsl":{"value":null,"status":"not_found","evidence":"","confidence":0.0}}}"""
SYSTEM_PROMPT = "\n\n".join((
    _INTRO + '\n{"fields":{"fai":{"value":null,"status":"not_found","evidence":"","confidence":0.0}}}',
    _FIELD_FORMAT,
    """识别顺序与归属：
1. 找到红色矩形框圈出的 FAI，这是本条记录的唯一目标，读取框内 FAI 编号。
2. 首先检查该 FAI 标记紧邻的位置，寻找同组的 SPC 标记并读取其中的纯字母代码（1～3 位大写英文字母：第一轮 A–Z、第二轮 AA–ZZ、第三轮 AAA–ZZZ，绝不含数字）。只有明确属于该 FAI 的 SPC 才能填写；附近没有 SPC 时留空，模糊或归属不明时标为 unreadable 或 ambiguous。不要使用邻近其他 FAI 的 SPC。即使没有找到 SPC，也必须继续识别当前 FAI 对应的其他字段。
3. 围绕红框中的 FAI 找到属于它的尺寸标注、几何公差框、说明文字和测量范围。结合标记的成组关系、引线、箭头和测量范围确认归属，不要仅凭距离最近就认定对应关系。截图中可能有多个 FAI 和相似公差框，不得混入其他检验点的内容。无法确认归属时标为 ambiguous，不要猜测。""",
    _FIELD_RULES.format(target="红框 FAI", current="当前 FAI"),
    _MARKED_EXAMPLES,
    _KEY_RULES.format(current="当前 FAI"),
))
USER_PROMPT = (
    "请抽取这张检验项截图中有直接证据的字段。先找到红色矩形框内的 FAI，"
    "再在它旁边寻找同组 SPC 标记及其纯字母代码（仅 1～3 位大写英文字母，不含数字）；"
    "然后围绕这个 FAI 确认对应的尺寸、几何公差框、说明和测量范围。"
    "只提取与框内 FAI 明确对应的参数，依据引线、标注和空间关系确认归属，"
    "不要把邻近其他 FAI/SPC 或其他尺寸项的内容并入本条记录。红框仅作定位提示，所有字段仍须有图中直接证据。"
)

MANUAL_SYSTEM_PROMPT = "\n\n".join((
    _INTRO + '\n{"target_status":"single","fields":{"fai":{"value":null,"status":"not_found","evidence":"","confidence":0.0}}}',
    _FIELD_FORMAT,
    """这是用户手动选取的原图区域。先根据图中标注分组、引线、箭头和测量范围判断能否确定唯一检验项。必须输出 target_status：
- single：能明确辨认一个目标。只抽取属于它的字段，FAI 编号只填图上可见的 1 至 6 位数字。若只有一个清晰的检验尺寸但看不到编号，仍填写可信的尺寸与公差，fai 留空。
- ambiguous：有多个可能目标且无法确认用户所指。返回空 fields，不得按位置、大小或距离猜选一个，不得拼接不同检验点的字段。
- none：看不到可辨认的检验项。返回空 fields。""",
    _FIELD_RULES.format(target="该检验项", current="该检验项"),
    _KEY_RULES.format(current="该检验项"),
))
MANUAL_USER_PROMPT = (
    "请识别这张手动选区截图中的单一检验项。先判断 target_status，再提取有直接视觉证据的字段"
    "（SPC 仅限 1～3 位纯大写英文字母，不含数字）。编号缺失时不要猜测，目标不明确时请返回空 fields。"
)


def _model_config() -> tuple[str, str, str]:
    endpoint = (
        os.environ.get("CLAW_VIEW_EXTRACTION_ENDPOINT")
        or os.environ.get("CLAW_VIEW_ENDPOINT", DEFAULT_ENDPOINT)
    )
    model = (
        os.environ.get("CLAW_VIEW_EXTRACTION_MODEL")
        or os.environ.get("CLAW_VIEW_MODEL", DEFAULT_MODEL)
    )
    api_key = os.environ.get("CLAW_VIEW_API_KEY", "")
    return endpoint.rstrip("/"), model, api_key


def _parse_response(
    content: str, *, manual_unmarked: bool = False,
) -> tuple[dict[str, str], dict[str, Any], bool]:
    text = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("模型没有返回 JSON 对象")
        payload = json.loads(text[start : end + 1])
    if not isinstance(payload, dict) or not isinstance(payload.get("fields"), dict):
        raise ValueError("模型 JSON 缺少 fields 对象")

    cleaned: dict[str, str] = {}
    normalized: dict[str, Any] = {}
    needs_review = False
    for name in FIELDS:
        item = payload["fields"].get(name)
        if name not in payload["fields"] or item is None:
            normalized[name] = {
                "value": None,
                "status": "not_found",
                "evidence": "",
                "confidence": 0.0,
            }
            continue
        if not isinstance(item, dict):
            normalized[name] = {
                "value": None,
                "status": "unreadable",
                "evidence": "",
                "confidence": 0.0,
            }
            needs_review = True
            continue
        status = item.get("status")
        if status not in {"found", "not_found", "unreadable", "ambiguous"}:
            status = "unreadable"
            needs_review = True
        raw_value = item.get("value")
        value = raw_value.strip() if isinstance(raw_value, str) else None
        try:
            confidence = float(item.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))
        if status == "found" and value:
            if name == "spc":
                if SPC_CODE_RE.fullmatch(value) and value.upper() not in _RESERVED_SPC_TOKENS:
                    value = value.upper()
                    cleaned[name] = value
                else:
                    value = None
                    status = "unreadable"
                    confidence = 0.0
                    needs_review = True
            else:
                cleaned[name] = value[:2000]
        elif status in {"ambiguous", "unreadable"}:
            needs_review = True
        normalized[name] = {
            "value": value,
            "status": status,
            "evidence": str(item.get("evidence") or "")[:500],
            "confidence": confidence,
        }
    if manual_unmarked:
        numbered = bool(re.fullmatch(r"\d{1,6}", cleaned.get("fai", "")))
        # Older responses lack target_status. Accept only an unambiguous numbered FAI.
        single = payload.get("target_status") == "single" or (
            "target_status" not in payload and numbered and not needs_review
        )
        if not single:
            # Even a malformed ambiguous response with 'found' fields must not
            # populate the table with values belonging to different targets.
            for name in cleaned:
                normalized[name].update(value=None, status="ambiguous", confidence=0.0)
            return {}, normalized, True
        if not numbered:
            # A single visible dimension can be useful even without an FAI number.
            if "fai" in cleaned:
                del cleaned["fai"]
                normalized["fai"].update(value=None, status="unreadable", confidence=0.0)
            needs_review = True
    return cleaned, normalized, needs_review


def _call_model(
    image_path: Path, endpoint: str, model: str, api_key: str,
    proxy_url: str | None = None, manual_unmarked: bool = False,
) -> str:
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    request_body = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": MANUAL_SYSTEM_PROMPT if manual_unmarked else SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": MANUAL_USER_PROMPT if manual_unmarked else USER_PROMPT,
                        },
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{encoded}"}},
                    ],
                },
            ],
            "temperature": 0,
            "max_tokens": 1600,
            "response_format": {"type": "json_object"},
            "chat_template_kwargs": {"enable_thinking": False},
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{endpoint}/chat/completions",
        data=request_body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    timeout = float(os.environ.get("CLAW_VIEW_EXTRACTION_TIMEOUT", "180"))
    try:
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            if proxy_url else urllib.request.ProxyHandler({})
        )
        with opener.open(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", errors="replace")
        raise RuntimeError(f"Qwen 服务 HTTP {exc.code}: {detail}") from exc
    choices = result.get("choices") or []
    if not choices:
        raise RuntimeError("Qwen 服务未返回 choices")
    content = choices[0].get("message", {}).get("content")
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("Qwen 服务返回了空识别结果")
    return content


def _run_extraction(
    store: ScanStore, record: dict[str, Any], record_id: str,
    endpoint: str, model: str, api_key: str,
    proxy_url: str | None,
) -> None:
    started = time.perf_counter()
    EXTRACTION_QUEUED.dec()
    EXTRACTION_ACTIVE.inc()
    result_status = "failed"
    version = int(record["crop_version"])
    digest = str(record["crop_sha256"])
    try:
        if PIPELINE_STOPPING.is_set():
            store.set_extraction_status(record_id, version, "failed", error="后端中断，请重新上传 PDF")
            result_status = "cancelled"
            return
        if not store.set_extraction_status(record_id, version, "processing"):
            result_status = "cancelled"
            return
        image_path = Path(record["effective_crop_path"])
        manual_unmarked = bool(record.get("is_manual") and not record.get("marker_bbox"))
        model_started = time.perf_counter()
        MODEL_ACTIVE.labels("field_extraction").inc()
        try:
            if manual_unmarked:
                content = _call_model(image_path, endpoint, model, api_key, proxy_url, True)
            else:
                content = _call_model(image_path, endpoint, model, api_key, proxy_url)
            MODEL_REQUESTS.labels("field_extraction", "success").inc()
        except Exception:
            MODEL_REQUESTS.labels("field_extraction", "error").inc()
            raise
        finally:
            MODEL_ACTIVE.labels("field_extraction").dec()
            MODEL_DURATION.labels("field_extraction").observe(time.perf_counter() - model_started)
        fields, normalized, needs_review = _parse_response(content, manual_unmarked=manual_unmarked)
        result = {
            "model": model,
            "prompt_version": MANUAL_PROMPT_VERSION if manual_unmarked else PROMPT_VERSION,
            "crop_version": version,
            "fields": normalized,
        }
        applied = store.apply_extraction(
            record_id, version, digest, fields, result,
            "needs_review" if needs_review else "completed",
        )
        if applied:
            result_status = "success"
            logger.info(
                "Field extraction finished",
                extra={
                    "event": "extraction_finished",
                    "component": "EXTRACTION",
                    "run_id": record["run_id"],
                    "record_id": record_id,
                    "model": model,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                    "result": "needs_review" if needs_review else "success",
                },
            )
        else:
            result_status = "cancelled"
    except Exception as exc:
        store.set_extraction_status(
            record_id, version, "failed", error=f"{type(exc).__name__}: {exc}"
        )
        logger.exception(
            "Field extraction failed",
            extra={
                "event": "extraction_failed",
                "component": "EXTRACTION",
                "run_id": record["run_id"],
                "record_id": record_id,
                "model": model,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
                "error_type": type(exc).__name__,
            },
        )
    finally:
        EXTRACTION_ACTIVE.dec()
        EXTRACTION_TOTAL.labels(result_status).inc()
        EXTRACTION_DURATION.observe(time.perf_counter() - started)


class _ExtractionJob(NamedTuple):
    run_id: str
    priority: bool
    future: Future[None]
    args: tuple[Any, ...]


class _ExtractionQueue(queue.Queue[_ExtractionJob | None]):
    """Manual FIFO priority queue + per-PDF round-robin automatic queue.

    queue.Queue holds its internal mutex around _init/_qsize/_put/_get.
    """

    def __init__(self, max_workers: int) -> None:
        self.max_workers = max(1, int(max_workers))
        super().__init__()

    def _init(self, maxsize: int) -> None:
        self._manual: deque[_ExtractionJob | None] = deque()
        self._automatic: OrderedDict[str, deque[_ExtractionJob]] = OrderedDict()

    def _qsize(self) -> int:
        return len(self._manual) + sum(len(jobs) for jobs in self._automatic.values())

    def _put(self, item: _ExtractionJob | None) -> None:
        if item is None or item.priority:
            self._manual.append(item)
            return
        # With K=1 preserve strict global FIFO; with K>1 round-robin across PDFs.
        key = item.run_id if self.max_workers > 1 else ""
        self._automatic.setdefault(key, deque()).append(item)

    def _get(self) -> _ExtractionJob | None:
        if self._manual:
            return self._manual.popleft()
        key, jobs = self._automatic.popitem(last=False)
        job = jobs.popleft()
        if jobs:
            self._automatic[key] = jobs
        return job


_MAX_WORKERS: int = CONCURRENCY.max_concurrent_runs
_EXTRACTION_QUEUE = _ExtractionQueue(_MAX_WORKERS)
_FUTURES: dict[Future[None], tuple[str, str, int]] = {}
_FUTURES_LOCK = threading.Lock()
_FUTURES_COND = threading.Condition(_FUTURES_LOCK)
_WORKERS: list[threading.Thread] = []
_SHUTDOWN_LOCK = threading.Lock()
_DRAINING = False


def _extraction_worker() -> None:
    while True:
        job = _EXTRACTION_QUEUE.get()
        try:
            if job is None:
                return
            if job.future.set_running_or_notify_cancel():
                try:
                    _run_extraction(*job.args)
                except BaseException as exc:
                    job.future.set_exception(exc)
                    logger.exception("Extraction worker error", extra={"run_id": job.run_id})
                else:
                    job.future.set_result(None)
        finally:
            _EXTRACTION_QUEUE.task_done()


def _start_workers_locked() -> None:
    _WORKERS[:] = [worker for worker in _WORKERS if worker.is_alive()]
    while len(_WORKERS) < _MAX_WORKERS:
        worker = threading.Thread(
            target=_extraction_worker,
            name=f"qwen-vl-extract-{len(_WORKERS) + 1}",
            daemon=True,
        )
        worker.start()
        _WORKERS.append(worker)


def extraction_pending(run_id: str) -> bool:
    """Return True if any queued or in-flight extraction belongs to run_id."""
    with _FUTURES_LOCK:
        return any(owner == run_id for owner, _, _ in _FUTURES.values())


def wait_for_extractions(run_id: str, timeout: float | None = None) -> bool:
    """Wait until all queued/in-flight extraction futures for run_id finish."""
    deadline = None if timeout is None else time.monotonic() + timeout
    with _FUTURES_COND:
        while any(owner == run_id for owner, _, _ in _FUTURES.values()):
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            _FUTURES_COND.wait(timeout=remaining)
        return True


def shutdown_extraction_workers(timeout: float | None = 15.0) -> None:
    """Drain accepted extraction work and stop worker threads cleanly."""
    global _DRAINING
    with _SHUTDOWN_LOCK:
        with _FUTURES_LOCK:
            _DRAINING = True
            workers = [worker for worker in _WORKERS if worker.is_alive()]
        if workers:
            _EXTRACTION_QUEUE.join()
            for _ in workers:
                _EXTRACTION_QUEUE.put(None)
            deadline = None if timeout is None else time.monotonic() + timeout
            for worker in workers:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                worker.join(timeout=remaining)
        with _FUTURES_LOCK:
            _WORKERS[:] = [worker for worker in _WORKERS if worker.is_alive()]
            _DRAINING = False


def configure_extraction_workers(max_workers: int) -> None:
    """Reconfigure extraction pool size after draining (primarily for tests)."""
    global _MAX_WORKERS
    target = max(1, int(max_workers))
    shutdown_extraction_workers()
    with _FUTURES_LOCK:
        _MAX_WORKERS = target
        _EXTRACTION_QUEUE.max_workers = target


def cancel_queued_extractions(run_id: str) -> int:
    # Snapshot under the lock: Future.cancel() can synchronously invoke callbacks.
    with _FUTURES_LOCK:
        futures = [future for future, (owner, _, _) in _FUTURES.items() if owner == run_id]
    cancelled = 0
    for future in futures:
        if future.cancel():
            cancelled += 1
    return cancelled


def cancel_record_extraction(record_id: str, *, before_version: int | None = None) -> int:
    """Cancel queued extraction jobs for one record, optionally only superseded versions."""
    with _FUTURES_LOCK:
        futures = [
            future
            for future, (_, target, version) in _FUTURES.items()
            if target == record_id and (before_version is None or version < before_version)
        ]
    cancelled = 0
    for future in futures:
        if future.cancel():
            cancelled += 1
    return cancelled


def _forget_future(future: Future[None]) -> None:
    if future.cancelled():
        EXTRACTION_QUEUED.dec()
    with _FUTURES_COND:
        _FUTURES.pop(future, None)
        _FUTURES_COND.notify_all()


def queue_record_extraction(
    store: ScanStore, run_id: str, record_id: str, *,
    priority: bool = False, retry_version: int | None = None,
    expected_version: int | None = None,
) -> bool:
    endpoint, model, api_key = _model_config()
    proxy_url = get_enabled_proxy_url()
    record = store.get_record(run_id, record_id)
    if not record or (retry_version is not None and record["crop_version"] != retry_version):
        return False
    version = int(record.get("crop_version") or 0)
    if expected_version is not None and version != expected_version:
        return False
    image_path = Path(record["effective_crop_path"])
    try:
        digest = hashlib.sha256(image_path.read_bytes()).hexdigest()
    except OSError as exc:
        message = "有效截图文件不存在" if isinstance(exc, FileNotFoundError) else f"读取截图失败: {exc}"
        store.set_extraction_status(record_id, version, "failed", error=message)
        return False
    prepared = store.prepare_extraction(
        record_id, digest, model, expected_version=version, retry=retry_version is not None,
    )
    if prepared is None:
        return False
    prepared_version = int(prepared["crop_version"])
    # Even if background recovery claims a freshly saved manual crop first, keep it prioritized.
    manual = bool(priority or prepared.get("is_manual") or prepared.get("user_crop_path"))
    future: Future[None] = Future()
    future.add_done_callback(_forget_future)
    args = (store, prepared, record_id, endpoint, model, api_key, proxy_url)
    try:
        with _FUTURES_LOCK:
            if _DRAINING or PIPELINE_STOPPING.is_set():
                raise RuntimeError("字段抽取服务正在停止")
            _start_workers_locked()
            _FUTURES[future] = (run_id, record_id, prepared_version)
            EXTRACTION_QUEUED.inc()
            _EXTRACTION_QUEUE.put(_ExtractionJob(run_id, manual, future, args))
    except Exception as exc:
        store.set_extraction_status(
            record_id, prepared_version, "failed", error=f"{type(exc).__name__}: {exc}",
        )
        raise
    # Cancellation can race between database preparation and submission.
    if store.cancellation_requested(run_id):
        future.cancel()
    return True


def select_page1_metadata_crops(
    modules: list[dict[str, Any]], output_dir: Path,
) -> tuple[Path | None, Path | None]:
    """Pick the revision table and title block crops from Page 1 Stage 1 modules."""
    revision_path: Path | None = None
    title_path: Path | None = None
    revision_idx: int | None = None
    for idx, module in enumerate(modules):
        raw_path = module.get("crop_path")
        if not raw_path or Path(str(raw_path)).name == "fallback.png":
            continue
        crop_path = Path(str(raw_path))
        if not crop_path.is_absolute():
            crop_path = output_dir / crop_path
        if not crop_path.is_file():
            continue
        desc = str(module.get("description") or "").casefold()
        if revision_path is None and any(kw in desc for kw in _REVISION_MODULE_KEYWORDS):
            revision_path = crop_path
            revision_idx = idx
            continue
        if title_path is None and idx != revision_idx and any(kw in desc for kw in _TITLE_BLOCK_MODULE_KEYWORDS):
            title_path = crop_path
    return revision_path, title_path


def _parse_page1_metadata_response(
    content: str, *, has_revision: bool, has_title: bool,
) -> dict[str, str]:
    text = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE)
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("模型没有返回 JSON 对象")
        payload = json.loads(text[start : end + 1])
    if not isinstance(payload, dict):
        raise ValueError("模型返回不是 JSON 对象")
    source = payload.get("fields") if isinstance(payload.get("fields"), dict) else payload
    cleaned: dict[str, str] = {}
    for key in ("project", "revision", "author", "date"):
        if key == "project" and not has_title:
            continue
        if key in {"author", "date"} and not has_revision:
            continue
        raw = source.get(key)
        if isinstance(raw, dict):
            if raw.get("status") != "found":
                continue
            raw = raw.get("value")
        if not isinstance(raw, str):
            continue
        value = " ".join(raw.split()) if key == "project" else raw.strip()
        if value:
            cleaned[key] = value
    return cleaned


_METADATA_EXTRACTING: dict[str, list[str]] = {}
_METADATA_EXTRACTING_LOCK = threading.Lock()


def page1_metadata_extracting_fields(run_id: str) -> list[str]:
    with _METADATA_EXTRACTING_LOCK:
        return list(_METADATA_EXTRACTING.get(run_id, ()))


def _call_page1_metadata_model(
    revision_path: Path | None,
    title_path: Path | None,
    endpoint: str,
    model: str,
    api_key: str,
    proxy_url: str | None = None,
    on_request_ready: Callable[[], None] | None = None,
) -> str:
    user_content: list[dict[str, Any]] = [
        {"type": "text", "text": PAGE1_METADATA_USER_PROMPT},
    ]
    for label, path in (("修订记录表：", revision_path), ("图纸标题栏：", title_path)):
        if path is None:
            continue
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        user_content.append({"type": "text", "text": label})
        user_content.append({
            "type": "image_url",
            "image_url": {"url": f"data:image/png;base64,{encoded}"},
        })
    request_body = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": PAGE1_METADATA_SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.1,
            "max_tokens": 4096,
            "chat_template_kwargs": {"enable_thinking": True},
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{endpoint}/chat/completions",
        data=request_body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    timeout = float(os.environ.get("CLAW_VIEW_EXTRACTION_TIMEOUT", "180"))
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        if proxy_url else urllib.request.ProxyHandler({})
    )
    if on_request_ready is not None:
        on_request_ready()
    try:
        with opener.open(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read(1000).decode("utf-8", errors="replace")
        raise RuntimeError(f"Qwen 服务 HTTP {exc.code}: {detail}") from exc
    choices = result.get("choices") or []
    if not choices:
        raise RuntimeError("Qwen 服务未返回 choices")
    content = choices[0].get("message", {}).get("content")
    if isinstance(content, list):
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("Qwen 服务返回了空识别结果")
    return content


def extract_page1_metadata(
    store: ScanStore, run_id: str, modules: list[dict[str, Any]], output_dir: Path,
    *, pdf_path: Path | None = None, page_path: Path | None = None,
) -> list[str]:
    """Use the best available source for each region, in a single request."""
    pending_fields = store.pending_page1_metadata_fields(run_id)
    if not pending_fields:
        return []
    visual_revision, visual_title = select_page1_metadata_crops(modules, output_dir)
    pdf_revision = pdf_title = None
    context = {"run_id": run_id, "stage": "page1_metadata", "page_index": 1, "component": "EXTRACTION"}
    if pdf_path and page_path:
        try:
            pdf_revision, pdf_title = crop_page1_metadata(
                pdf_path, page_path, output_dir,
                cancelled=lambda: store.cancellation_requested(run_id),
            )
        except Exception as exc:
            logger.warning("Page 1 PDF crop failed (%s), using Stage 1", type(exc).__name__, extra=context)
    revision_path = pdf_revision or visual_revision
    title_path = pdf_title or visual_title
    logger.info(
        "Page 1 metadata sources: revision=%s, title=%s",
        "pymupdf" if pdf_revision else "stage1" if visual_revision else "no matching table",
        "pymupdf" if pdf_title else "stage1" if visual_title else "no matching block",
        extra=context,
    )
    if revision_path is None and title_path is None:
        return []
    allowed_by_crops: set[str] = set()
    if title_path is not None:
        allowed_by_crops.update(("project", "revision"))
    if revision_path is not None:
        allowed_by_crops.update(("revision", "author", "drawing_date"))
    target_fields = [field for field in pending_fields if field in allowed_by_crops]
    if not target_fields or PIPELINE_STOPPING.is_set() or store.cancellation_requested(run_id):
        return []
    endpoint, model, api_key = _model_config()
    if not endpoint or not model:
        return []
    proxy_url = get_enabled_proxy_url()

    def mark_request_sent() -> None:
        with _METADATA_EXTRACTING_LOCK:
            _METADATA_EXTRACTING[run_id] = list(target_fields)

    started = time.perf_counter()
    MODEL_ACTIVE.labels("page1_metadata").inc()
    try:
        try:
            content = _call_page1_metadata_model(
                revision_path, title_path, endpoint, model, api_key, proxy_url,
                on_request_ready=mark_request_sent,
            )
            MODEL_REQUESTS.labels("page1_metadata", "success").inc()
        except Exception:
            MODEL_REQUESTS.labels("page1_metadata", "error").inc()
            raise
        finally:
            MODEL_ACTIVE.labels("page1_metadata").dec()
            MODEL_DURATION.labels("page1_metadata").observe(time.perf_counter() - started)
        fields = _parse_page1_metadata_response(
            content, has_revision=revision_path is not None, has_title=title_path is not None,
        )
        missing = [key for key in target_fields if ("date" if key == "drawing_date" else key) not in fields]
        if missing:
            logger.info("Page 1 metadata response omitted or invalid: %s", ", ".join(missing), extra=context)
        return store.fill_page1_metadata(run_id, fields)
    finally:
        with _METADATA_EXTRACTING_LOCK:
            _METADATA_EXTRACTING.pop(run_id, None)
