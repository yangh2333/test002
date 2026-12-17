"""纪要生成：把长转写文本按窗口做「map-reduce」，最终输出结构化会议纪要。"""
from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, List, Optional

import httpx

from .audio import fmt_hms


class LLMError(RuntimeError):
    pass


WINDOW_SYSTEM = (
    "你是一名资深的会议记录员。你会收到一段会议语音转写文本（由语音识别生成，可能包含错别字、"
    "缺少标点、说话人未区分）。请提炼这一段的核心信息，供后续汇总使用。"
)

WINDOW_USER = """请阅读下面的会议转写片段（第 {index}/{total} 段，约 {start}-{end}），输出这一段的内容要点。

要求：
1. 只使用文本中出现的信息，严禁推测或编造；不确定的内容写“未明确”。
2. 尽量保留关键数字、金额、日期、人名、产品/项目名等专有名词。
3. 使用 Markdown 无序列表，按下列四类组织，某一类没有内容时写“无”：
   - **讨论议题**：
   - **关键观点/数据**：
   - **达成结论/决定**：
   - **待办与责任人**：
4. 语言简洁，只写事实，不要客套话、不要评价这段文本，篇幅 200-400 字。

转写文本：
{text}
"""

FINAL_SYSTEM = (
    "你是一名资深会议记录员兼管理者助理，擅长把冗长混乱的会议转写整理成结构清晰、"
    "可直接发给团队执行的中文会议纪要。你只依据给定材料写作，从不编造。"
)

FINAL_USER = """请根据下面的材料，整理一份正式的中文会议纪要。

【会议基础信息】
- 会议名称/主题：{title}
- 录音时间：{recorded_at}
- 录音时长：{duration}
- 转写字数：约 {words} 字

【材料】
{material}

【输出要求】
严格按以下 Markdown 结构输出，不要添加任何多余的开头或结尾说明：

# {title}

## 一、会议概览
- **时间**：
- **时长**：{duration}
- **主题**：
- **参会人**：（材料未提及则写“未提及”）

## 二、核心结论（3-6 条）
用无序列表，每条一句话讲清结论或决定。

## 三、议题与讨论
每个议题用三级标题 `### 议题：xxx`，下面用无序列表写「讨论要点」「关键数据」「结论」。议题按材料中的重要程度排序。

## 四、决策与待办
用 Markdown 表格输出，没有则写“无”：
| 序号 | 事项 | 负责人 | 截止时间 | 备注 |
| --- | --- | --- | --- | --- |

## 五、风险与遗留问题
无序列表，列出未解决的分歧、依赖、风险点；没有则写“无”。

## 六、后续建议
2-4 条可执行建议，每条一句话。

注意：
- 全部内容必须来自材料，材料中没有的信息写“未提及”，不要虚构人名、数字和结论。
- 把相对时间（如“下周三”“这个月底”）结合录音时间换算成具体日期，无法确定时保留原表述。
- 删掉口头语、重复内容和无意义寒暄，语言专业、简洁。
"""


def _strip_fence(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
        t = re.sub(r"\s*```$", "", t)
    return t.strip()


def _err_text(resp: httpx.Response) -> str:
    try:
        data = resp.json()
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err)
            if err:
                return str(err)
            if data.get("message"):
                return str(data["message"])
        return resp.text[:300]
    except Exception:
        return (resp.text or "")[:300]


def _responses_payload(model: str, messages: List[dict], max_tokens: int) -> dict:
    """把 Chat Completions 的 messages 转成 Responses API 的入参。"""
    system_parts = [m.get("content") or "" for m in messages if m.get("role") == "system"]
    items = [
        {"role": m.get("role") or "user",
         "content": [{"type": "input_text", "text": m.get("content") or ""}]}
        for m in messages if m.get("role") != "system"
    ]
    payload = {
        "model": model,
        "input": items,
        "max_output_tokens": max_tokens,
        "store": False,
    }
    if system_parts:
        payload["instructions"] = "\n\n".join(p for p in system_parts if p)
    return payload


def _parse_responses(data: dict) -> str:
    text = data.get("output_text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    parts: List[str] = []
    for item in data.get("output") or []:
        if not isinstance(item, dict) or item.get("type") not in (None, "message"):
            continue
        for block in item.get("content") or []:
            if not isinstance(block, dict):
                continue
            block_type = block.get("type") or "output_text"
            if block_type in ("output_text", "text") and isinstance(block.get("text"), str):
                parts.append(block["text"])
    return "".join(parts).strip()


def chat(cfg: dict, messages: List[dict], max_tokens: Optional[int] = None) -> str:
    base_url = str(cfg.get("base_url") or "").rstrip("/")
    api_key = str(cfg.get("api_key") or "")
    model = str(cfg.get("model") or "")
    wire_api = str(cfg.get("wire_api") or "chat").lower()
    if not api_key:
        raise LLMError("尚未配置大模型 API Key，请先到「设置」中填写")
    limit = int(max_tokens or cfg.get("max_tokens") or 4000)
    if wire_api == "responses":
        payload = _responses_payload(model, messages, limit)
        url = f"{base_url}/responses"
    else:
        payload = {
            "model": model,
            "messages": messages,
            "temperature": float(cfg.get("temperature") or 0.3),
            "stream": False,
            "max_tokens": limit,
        }
        url = f"{base_url}/chat/completions"
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    timeout = httpx.Timeout(connect=20.0, read=900.0, write=60.0, pool=30.0)

    last = ""
    for attempt in range(3):
        try:
            resp = httpx.post(url, headers=headers, json=payload, timeout=timeout)
        except httpx.TimeoutException:
            last = "大模型响应超时，正在重试"
        except httpx.HTTPError as e:
            last = f"无法连接大模型服务：{e.__class__.__name__}（请检查网络与 Base URL）"
        else:
            if resp.status_code in (401, 403):
                raise LLMError("大模型 API Key 无效或无权限，请在「设置」中检查")
            if resp.status_code == 404:
                if wire_api == "responses":
                    raise LLMError(
                        "网关不支持 /responses 接口。Codex 网关需要用「Responses」协议；"
                        "若该地址只支持 /chat/completions，请在设置里把协议改成 Chat Completions"
                    )
                raise LLMError("大模型接口地址不存在，请检查 Base URL（应类似 https://api.xxx.com/v1）")
            if resp.status_code == 429 or resp.status_code >= 500:
                last = f"大模型服务繁忙（{resp.status_code}），正在重试"
            elif resp.status_code >= 400:
                raise LLMError(f"大模型返回错误（{resp.status_code}）：{_err_text(resp)}")
            else:
                try:
                    data = resp.json()
                    if wire_api == "responses":
                        content = _parse_responses(data)
                    else:
                        msg = data["choices"][0]["message"]
                        content = msg.get("content") or msg.get("reasoning_content") or ""
                except Exception:
                    raise LLMError("大模型返回格式异常，请确认模型名称与接口协议是否匹配")
                content = _strip_fence(str(content))
                if not content:
                    last = "大模型返回内容为空，正在重试"
                else:
                    return content
        if attempt < 2:
            time.sleep(6 * (attempt + 1))
    raise LLMError(last or "大模型调用失败")


def build_windows(segments: List[dict], max_chars: int) -> List[dict]:
    windows: List[dict] = []
    cur: List[str] = []
    size = 0
    start = end = 0.0
    started = False
    for seg in segments:
        line = f"[{fmt_hms(seg['start'])}] {seg['text']}"
        if not started:
            start = seg["start"]
            started = True
        cur.append(line)
        size += len(seg["text"])
        end = seg["end"]
        if size >= max_chars:
            windows.append({"text": "\n".join(cur), "start": start, "end": end})
            cur, size, started = [], 0, False
    if cur:
        windows.append({"text": "\n".join(cur), "start": start, "end": end})
    return windows


def summarize(
    segments: Optional[List[dict]],
    plain_text: str,
    meta: dict,
    cfg: dict,
    on_progress: Optional[Callable[[float, str], None]] = None,
    is_canceled: Optional[Callable[[], bool]] = None,
) -> str:
    max_chars = int(cfg.get("window_chars") or 6000)
    concurrency = max(1, min(int(cfg.get("concurrency") or 2), 4))

    if not (plain_text or "").strip() and not segments:
        raise LLMError("没有可用的转写文本，无法生成纪要")

    if segments:
        windows = build_windows(segments, max_chars)
    else:
        windows = []
        text = plain_text or ""
        for i in range(0, len(text), max_chars):
            windows.append({"text": text[i:i + max_chars], "start": 0.0, "end": 0.0})
        if not windows:
            windows = [{"text": text, "start": 0.0, "end": 0.0}]

    total = len(windows)
    words = len(plain_text or "")

    def check():
        if is_canceled and is_canceled():
            raise InterruptedError("任务已取消")

    if on_progress:
        on_progress(0.02, "整理转写内容")

    if total == 1:
        material = windows[0]["text"]
        if on_progress:
            on_progress(0.35, "撰写会议纪要")
    else:
        notes: List[str] = [""] * total
        done = 0

        def work(idx: int) -> None:
            check()
            prompt = WINDOW_USER.format(
                index=idx + 1, total=total,
                start=fmt_hms(windows[idx]["start"]), end=fmt_hms(windows[idx]["end"]),
                text=windows[idx]["text"],
            )
            notes[idx] = chat(cfg, [
                {"role": "system", "content": WINDOW_SYSTEM},
                {"role": "user", "content": prompt},
            ], max_tokens=1200)

        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            futures = [pool.submit(work, i) for i in range(total)]
            for fut in futures:
                fut.result()
                done += 1
                if on_progress:
                    on_progress(0.02 + 0.6 * done / total,
                                f"提炼分段要点 {done}/{total}")
        material = "\n\n".join(
            f"### 第 {i + 1} 段（{fmt_hms(w['start'])}-{fmt_hms(w['end'])}）\n{notes[i]}"
            for i, w in enumerate(windows)
        )
        if on_progress:
            on_progress(0.7, "汇总生成纪要")

    check()
    prompt = FINAL_USER.format(
        title=meta.get("title") or "会议纪要",
        recorded_at=meta.get("recorded_at") or "未提及",
        duration=meta.get("duration_text") or "未提及",
        words=words,
        material=material,
    )
    result = chat(cfg, [
        {"role": "system", "content": FINAL_SYSTEM},
        {"role": "user", "content": prompt},
    ], max_tokens=int(cfg.get("max_tokens") or 4000))
    if on_progress:
        on_progress(1.0, "纪要完成")
    return result.strip()
