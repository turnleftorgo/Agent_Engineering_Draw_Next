from __future__ import annotations

import base64
import hashlib
import json
import itertools
import os
import queue
import re
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import Future
from pathlib import Path
from typing import Any

from .store import ScanStore
from .model_settings import get_enabled_proxy_url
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
PROMPT_VERSION = "inspection-crop-v7-nonthinking-examples"
SYSTEM_PROMPT = """你是机械工程图纸检验记录的视觉字段抽取器。只根据用户提供的这张检验截图识别字段，不推测图片中没有明确显示的内容。

必须只输出一个合法 JSON 对象，不要 Markdown、代码围栏、解释或额外字段。格式：
{"fields":{"fai":{"value":null,"status":"not_found","evidence":"","confidence":0.0}}}

fields 可包含以下任意键：fai、spc、description、nominal、usl、lsl、hundred_percent、dc、points；这些字段都是可选的，并非每张截图都会出现。没有证据的字段可以省略，也可以返回 value=null、status=not_found。每个实际返回的字段使用 value、status、evidence、confidence。value 仅为可见原文字符串或 null；status 只能是 found、not_found、unreadable、ambiguous；confidence 为 0 到 1。

识别顺序与归属：
1. 找到红色矩形框圈出的 FAI，这是本条记录的唯一目标，读取框内 FAI 编号。
2. 首先检查该 FAI 标记紧邻的位置，寻找同组的 SPC 标记并读取其中代码。只有明确属于该 FAI 的 SPC 才能填写；附近没有 SPC 时留空，模糊或归属不明时标为 unreadable 或 ambiguous。不要使用邻近其他 FAI 的 SPC。即使没有找到 SPC，也必须继续识别当前 FAI 对应的其他字段。
3. 围绕红框中的 FAI 找到属于它的尺寸标注、几何公差框、说明文字和测量范围。结合标记的成组关系、引线、箭头和测量范围确认归属，不要仅凭距离最近就认定对应关系。截图中可能有多个 FAI 和相似公差框，不得混入其他检验点的内容。无法确认归属时标为 ambiguous，不要猜测。

字段定义：
- fai：与该检验要求关联的 FAI 编号/标记。
- spc：先在红框 FAI 旁寻找同组的 SPC 标记，填写其中代码。仅在关联关系明确时填写。
- description：只填写与检验项关联的独立文字说明、特征名称或检验指令。单独的尺寸标注（例如“0.88 ±0.10”）属于 nominal/usl/lsl，不能复制到 description；没有独立文字说明时留空/ not_found。
- nominal：当前 FAI 对应的普通尺寸标注中的名义值/基本值。例如“0.88 ±0.10”中的 nominal 是“0.88”。单独矩形框包围的基本尺寸（例如方框内 2.956），确认属于当前 FAI 时填写 nominal="2.956"；方框本身不提供上、下偏差。不要将几何公差框中的公差值填入 nominal。
- usl、lsl：普通尺寸公差填写相对于 nominal 的有符号偏差，不填写计算后的绝对边界。对于“0.88 ±0.10”，必须输出 usl="+0.10"、lsl="-0.10"；严禁计算或输出“0.98”和“0.78”。对于“0.88 +0.05/-0.02”，必须分别原样输出 usl="+0.05"、lsl="-0.02"。只有单侧公差时，只填写图上明确给出的那一侧，另一侧为 not_found。若图纸直接标出明确的上/下偏差，按其上、下方向保留符号；不得把偏差加减到 nominal 上换算绝对极限值。只有无法辨认正负方向时才标为 ambiguous/unreadable，不得静默丢弃符号或把同一个无符号值同时填入 USL 和 LSL。
- 几何公差特殊规则：如果红框 FAI 对应的是带几何公差符号的分格公差框，无论是轮廓度、位置度、平面度等符号，都把该框中对应的公差数值原样填入 usl，即使没有 nominal 或数值没有正号；例如 [轮廓度符号 | 0.25 | B | C] 填 usl="0.25"，lsl 留空/not_found。B、C 等基准字母及几何公差符号不是数值，不要填入 nominal、usl 或 lsl。不要把几何公差值填入 nominal。公差框含多行或多个公差值时，只有能确认当前 FAI 对应哪一个值才填写；否则标为 ambiguous。此规则优先于普通尺寸偏差规则。
- hundred_percent：明确的 100% 检验标记或文字。
- dc：明确的 DC 标记。
- points：明确属于当前 FAI 的测量点/位置编号或范围，保留原文；例如对应公差框下方的 C↔D。

示例仅用于说明字段映射，不能当作实际截图的证据或照抄数值：
示例一：红框 FAI 为 9，同组 SPC 为 I，对应普通尺寸为 0.88 ±0.10，没有独立说明文字：
{"fields":{"fai":{"value":"9","status":"found","evidence":"红框 FAI 9","confidence":1.0},"spc":{"value":"I","status":"found","evidence":"FAI 旁 SPC I","confidence":1.0},"description":{"value":null,"status":"not_found","evidence":"","confidence":0.0},"nominal":{"value":"0.88","status":"found","evidence":"尺寸 0.88 ±0.10","confidence":1.0},"usl":{"value":"+0.10","status":"found","evidence":"尺寸 ±0.10 上偏差","confidence":1.0},"lsl":{"value":"-0.10","status":"found","evidence":"尺寸 ±0.10 下偏差","confidence":1.0}}}
示例二：红框 FAI 为 740，附近没有同组 SPC，对应几何公差框为 [轮廓度符号 | 0.25 | B | C]：
{"fields":{"fai":{"value":"740","status":"found","evidence":"红框 FAI 740","confidence":1.0},"spc":{"value":null,"status":"not_found","evidence":"","confidence":0.0},"description":{"value":null,"status":"not_found","evidence":"","confidence":0.0},"nominal":{"value":null,"status":"not_found","evidence":"","confidence":0.0},"usl":{"value":"0.25","status":"found","evidence":"对应轮廓度公差框 0.25","confidence":1.0},"lsl":{"value":null,"status":"not_found","evidence":"","confidence":0.0}}}

关键规则：并非每张截图都包含上述所有字段，尤其 DC 可能完全不存在。未出现时可以省略该键，也可返回 value=null、status=not_found；出现但不可辨认时为 unreadable；无法确认它属于当前 FAI 时为 ambiguous。不要为了满足字段清单而虚构占位值；不要从常识推测、不要把表格上下文当成图片证据。普通尺寸公差栏严格记录带符号的偏差，绝不计算绝对极限值；几何公差框中的公差数值按特殊规则填入 USL。尺寸数值不能重复塞入 description。只有 status=found 且 value 有直接视觉证据时才给出非空 value。evidence 用简短文字指出图中依据；无证据时为空字符串。"""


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


def _parse_response(content: str) -> tuple[dict[str, str], dict[str, Any], bool]:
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
        if status == "found" and value:
            cleaned[name] = value[:2000]
        elif status in {"ambiguous", "unreadable"}:
            needs_review = True
        try:
            confidence = float(item.get("confidence") or 0)
        except (TypeError, ValueError):
            confidence = 0.0
        normalized[name] = {
            "value": value,
            "status": status,
            "evidence": str(item.get("evidence") or "")[:500],
            "confidence": max(0.0, min(1.0, confidence)),
        }
    return cleaned, normalized, needs_review


def _call_model(
    image_path: Path, endpoint: str, model: str, api_key: str,
    proxy_url: str | None = None,
) -> str:
    encoded = base64.b64encode(image_path.read_bytes()).decode("ascii")
    request_body = json.dumps(
        {
            "model": model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "text",
                            "text": (
                                "请抽取这张检验项截图中有直接证据的字段。先找到红色矩形框内的 FAI，"
                                "再在它旁边寻找同组 SPC 标记及代码；然后围绕这个 FAI 确认对应的尺寸、几何公差框、说明和测量范围。"
                                "只提取与框内 FAI 明确对应的参数。依据图中的引线、标注和空间关系确认归属，"
                                "不要把邻近其他 FAI/SPC 或其他尺寸项的内容并入本条记录。红框是定位提示，不是字段值来源；"
                                "所有字段仍须有图中直接证据。"
                            ),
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
    if not store.set_extraction_status(record_id, version, "processing"):
        EXTRACTION_ACTIVE.dec()
        EXTRACTION_DURATION.observe(time.perf_counter() - started)
        EXTRACTION_TOTAL.labels("cancelled").inc()
        return
    try:
        image_path = Path(record["effective_crop_path"])
        model_started = time.perf_counter()
        MODEL_ACTIVE.labels("field_extraction").inc()
        try:
            content = _call_model(image_path, endpoint, model, api_key, proxy_url)
            MODEL_REQUESTS.labels("field_extraction", "success").inc()
        except Exception:
            MODEL_REQUESTS.labels("field_extraction", "error").inc()
            raise
        finally:
            MODEL_ACTIVE.labels("field_extraction").dec()
            MODEL_DURATION.labels("field_extraction").observe(time.perf_counter() - model_started)
        fields, normalized, needs_review = _parse_response(content)
        result = {
            "model": model,
            "prompt_version": PROMPT_VERSION,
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
                extra={"event": "extraction_finished", "run_id": record["run_id"],
                       "record_id": record_id, "result": "success"},
            )
    except Exception as exc:
        store.set_extraction_status(
            record_id, version, "failed", error=f"{type(exc).__name__}: {exc}"
        )
        logger.exception(
            "Field extraction failed",
            extra={"event": "extraction_failed", "run_id": record["run_id"],
                   "record_id": record_id, "error_type": type(exc).__name__},
        )
    finally:
        EXTRACTION_ACTIVE.dec()
        EXTRACTION_TOTAL.labels(result_status).inc()
        EXTRACTION_DURATION.observe(time.perf_counter() - started)


_EXTRACTION_QUEUE: queue.PriorityQueue[tuple[int, int, Future[Any], tuple[Any, ...]]] = queue.PriorityQueue()
_QUEUE_SEQUENCE = itertools.count()
_FUTURES: dict[Future[Any], str] = {}
_FUTURES_LOCK = threading.Lock()
_WORKER: threading.Thread | None = None


def _extraction_worker() -> None:
    while True:
        _, _, future, args = _EXTRACTION_QUEUE.get()
        try:
            if future.set_running_or_notify_cancel():
                try:
                    result = _run_extraction(*args)
                except BaseException as exc:
                    future.set_exception(exc)
                else:
                    future.set_result(result)
        finally:
            _EXTRACTION_QUEUE.task_done()


def _start_worker_locked() -> None:
    global _WORKER
    if _WORKER is None or not _WORKER.is_alive():
        _WORKER = threading.Thread(target=_extraction_worker, name="qwen-vl-extract", daemon=True)
        _WORKER.start()


def cancel_queued_extractions(run_id: str) -> None:
    # Snapshot under the lock: Future.cancel() can synchronously invoke callbacks.
    with _FUTURES_LOCK:
        futures = [future for future, owner in _FUTURES.items() if owner == run_id]
    for future in futures:
        future.cancel()


def _forget_future(future: Future[Any]) -> None:
    if future.cancelled():
        EXTRACTION_QUEUED.dec()
    with _FUTURES_LOCK:
        _FUTURES.pop(future, None)


def queue_record_extraction(store: ScanStore, run_id: str, record_id: str, *, priority: bool = False) -> bool:
    endpoint, model, api_key = _model_config()
    proxy_url = get_enabled_proxy_url()
    record = store.get_record(run_id, record_id)
    if not record:
        return False
    image_path = Path(record["effective_crop_path"])
    if not image_path.is_file():
        store.set_extraction_status(
            record_id, int(record.get("crop_version") or 0), "failed",
            error="有效截图文件不存在",
        )
        return False
    digest = hashlib.sha256(image_path.read_bytes()).hexdigest()
    prepared = store.prepare_extraction(record_id, digest, model)
    if prepared is None:
        return False
    EXTRACTION_QUEUED.inc()
    future: Future[Any] = Future()
    with _FUTURES_LOCK:
        _FUTURES[future] = run_id
        _start_worker_locked()
    future.add_done_callback(_forget_future)
    _EXTRACTION_QUEUE.put((0 if priority else 1, next(_QUEUE_SEQUENCE), future,
                           (store, prepared, record_id, endpoint, model, api_key, proxy_url)))
    # Cancellation can race between database preparation and submission.
    if store.cancellation_requested(run_id):
        future.cancel()
    return True
