"""任务管理：排队、切分、并发转写、生成纪要、取消与断点续跑。"""
from __future__ import annotations

import json
import math
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Dict, List, Optional

from . import paths
from .asr import ASRClient
from .audio import extract_chunks, fmt_hms, probe_info
from .config import ConfigStore
from .summarize import LLMError, summarize

RUNNING_STATES = ("queued", "preparing", "transcribing", "summarizing")


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _job_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]


class JobManager:
    def __init__(self, config: ConfigStore) -> None:
        self.config = config
        self._lock = threading.RLock()
        self._jobs: Dict[str, dict] = {}
        self._cancels: Dict[str, threading.Event] = {}
        self._last_save: Dict[str, float] = {}
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="job")
        self._load()

    # ---------- 持久化 ----------
    def _job_dir(self, jid: str) -> str:
        return os.path.join(paths.jobs_dir(), jid)

    def _job_file(self, jid: str) -> str:
        return os.path.join(self._job_dir(jid), "job.json")

    def _save(self, job: dict, force: bool = False) -> None:
        jid = job["id"]
        if not force:
            last = self._last_save.get(jid, 0)
            if time.time() - last < 1.5:
                return
        self._last_save[jid] = time.time()
        os.makedirs(self._job_dir(jid), exist_ok=True)
        path = self._job_file(jid)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(job, f, ensure_ascii=False)
        os.replace(tmp, path)

    def _load(self) -> None:
        root = paths.jobs_dir()
        for name in os.listdir(root):
            f = os.path.join(root, name, "job.json")
            if not os.path.isfile(f):
                continue
            try:
                with open(f, "r", encoding="utf-8") as fh:
                    job = json.load(fh)
                if job.get("status") in RUNNING_STATES:
                    job["status"] = "failed"
                    job["error"] = "程序上次运行时中断，可点击「重试」继续（已完成的分片会自动跳过）"
                    job["stage"] = "已中断"
                self._jobs[job["id"]] = job
            except Exception:
                continue

    # ---------- 查询 ----------
    def list(self) -> List[dict]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda j: j.get("created_at", ""), reverse=True)
            return [self._brief(j) for j in jobs]

    def _brief(self, job: dict) -> dict:
        return {
            "id": job["id"],
            "title": job.get("title") or "",
            "status": job.get("status"),
            "stage": job.get("stage") or "",
            "progress": job.get("progress") or 0,
            "duration": job.get("duration") or 0,
            "created_at": job.get("created_at") or "",
            "has_summary": bool(job.get("summary")),
        }

    def get(self, jid: str) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(jid)
            return json.loads(json.dumps(job)) if job else None

    def public(self, jid: str, light: bool = False) -> Optional[dict]:
        with self._lock:
            job = self._jobs.get(jid)
            if not job:
                return None
            keys = ("id", "title", "source_path", "duration", "size", "status", "stage", "progress",
                    "chunks_total", "chunks_done", "chunks_failed", "error", "summary", "summary_error",
                    "created_at", "updated_at", "started_at", "finished_at", "edited", "options",
                    "recorded_at", "word_count")
            out = {k: job.get(k) for k in keys}
            out["has_summary"] = bool(job.get("summary"))
            if not light:
                out["transcript"] = job.get("transcript") or ""
                out["segments"] = job.get("segments") or []
        return out

    # ---------- 操作 ----------
    def create(self, source_path: str, title: Optional[str] = None,
               options: Optional[dict] = None) -> dict:
        source_path = os.path.abspath(source_path)
        if not os.path.isfile(source_path):
            raise FileNotFoundError(f"找不到文件：{source_path}")
        asr_cfg = self.config.get("asr")
        opts = {
            "language": (options or {}).get("language") or asr_cfg.get("language") or "zh",
            "chunk_seconds": int((options or {}).get("chunk_seconds") or asr_cfg.get("chunk_seconds") or 600),
        }
        stem = os.path.splitext(os.path.basename(source_path))[0]
        mtime = datetime.fromtimestamp(os.path.getmtime(source_path))
        job = {
            "id": _job_id(),
            "title": (title or "").strip() or stem or "未命名录音",
            "source_path": source_path,
            "duration": 0,
            "size": os.path.getsize(source_path),
            "recorded_at": mtime.strftime("%Y-%m-%d %H:%M"),
            "status": "queued",
            "stage": "排队中",
            "progress": 0,
            "chunks_total": 0,
            "chunks_done": 0,
            "chunks_failed": 0,
            "segments": [],
            "transcript": "",
            "summary": "",
            "summary_error": "",
            "error": "",
            "edited": False,
            "options": opts,
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
            "started_at": "",
            "finished_at": "",
        }
        with self._lock:
            self._jobs[job["id"]] = job
            self._cancels[job["id"]] = threading.Event()
            self._save(job, force=True)
        self._executor.submit(self._run, job["id"])
        return self._brief(job)

    def retry(self, jid: str) -> dict:
        with self._lock:
            job = self._jobs.get(jid)
            if not job:
                raise KeyError("任务不存在")
            if job["status"] in RUNNING_STATES:
                raise RuntimeError("任务正在运行中")
            job.update({
                "status": "queued", "stage": "排队中", "progress": 0,
                "error": "", "chunks_done": 0, "chunks_failed": 0,
                "started_at": "", "finished_at": "",
            })
            self._cancels[jid] = threading.Event()
            self._save(job, force=True)
        self._executor.submit(self._run, jid)
        return self._brief(self._jobs[jid])

    def regenerate_summary(self, jid: str) -> dict:
        with self._lock:
            job = self._jobs.get(jid)
            if not job:
                raise KeyError("任务不存在")
            if not (job.get("segments") or job.get("transcript")):
                raise RuntimeError("还没有转写文本，无法生成纪要")
            if job["status"] in RUNNING_STATES and job["status"] != "done":
                raise RuntimeError("任务正在运行中")
            job.update({"status": "queued", "stage": "排队生成纪要", "progress": 0,
                        "error": "", "summary_error": "", "started_at": _now_iso(),
                        "finished_at": ""})
            self._cancels[jid] = threading.Event()
            self._save(job, force=True)
        self._executor.submit(self._run_summary_only, jid)
        return self._brief(job)

    def cancel(self, jid: str) -> None:
        with self._lock:
            ev = self._cancels.get(jid)
            if ev:
                ev.set()
            job = self._jobs.get(jid)
            if job and job["status"] == "queued":
                job["status"] = "canceled"
                job["stage"] = "已取消"
                self._save(job, force=True)

    def update_transcript(self, jid: str, text: str) -> None:
        with self._lock:
            job = self._jobs.get(jid)
            if not job:
                raise KeyError("任务不存在")
            if job["status"] in RUNNING_STATES:
                raise RuntimeError("任务运行中，暂不能修改文本")
            job["transcript"] = text
            job["edited"] = True
            job["word_count"] = len(text)
            self._save(job, force=True)

    def remove(self, jid: str) -> None:
        with self._lock:
            ev = self._cancels.get(jid)
            if ev:
                ev.set()
            self._jobs.pop(jid, None)
            self._cancels.pop(jid, None)
        shutil.rmtree(self._job_dir(jid), ignore_errors=True)

    def stats(self) -> dict:
        with self._lock:
            running = sum(1 for j in self._jobs.values() if j["status"] in RUNNING_STATES)
            return {"total": len(self._jobs), "running": running}

    # ---------- 内部更新 ----------
    def _update(self, jid: str, force: bool = False, **fields) -> None:
        with self._lock:
            job = self._jobs.get(jid)
            if not job:
                return
            job.update(fields)
            job["updated_at"] = _now_iso()
            self._save(job, force=force)

    def _progress(self, jid: str, progress: float, stage: Optional[str] = None) -> None:
        fields = {"progress": round(max(0.0, min(99.5, progress)), 1)}
        if stage:
            fields["stage"] = stage
        self._update(jid, **fields)

    # ---------- 流水线 ----------
    def _run(self, jid: str) -> None:
        cancel = self._cancels.get(jid) or threading.Event()
        try:
            job = self.get(jid)
            if not job:
                return
            if job["status"] == "canceled":
                return
            asr_cfg = self.config.get("asr")
            if not asr_cfg.get("api_key"):
                raise RuntimeError("尚未配置语音识别 API Key，请先到「设置」中填写并保存")
            self._update(jid, force=True, status="preparing", stage="读取音频信息",
                         progress=1, error="", started_at=_now_iso())
            src = job["source_path"]
            if not os.path.isfile(src):
                raise RuntimeError("找不到源文件，可能已被移动或删除：" + src)

            info = probe_info(src)
            duration = info.get("duration") or 0
            if duration <= 0:
                raise RuntimeError("无法读取音频时长，文件可能损坏或没有音轨")
            if not info.get("has_audio"):
                raise RuntimeError("该文件没有音轨，请换一个音频或视频文件")
            chunk_sec = int(job["options"].get("chunk_seconds") or 600)
            total = max(1, math.ceil(duration / chunk_sec))
            self._update(jid, force=True, duration=duration, chunks_total=total)

            work = os.path.join(self._job_dir(jid), "work")
            seg_dir = os.path.join(work, "segments")
            os.makedirs(seg_dir, exist_ok=True)

            if job.get("transcript"):
                # 已有转写文本（重试/取消后续跑），直接进入纪要
                segments = [] if job.get("edited") else (job.get("segments") or [])
                transcript = job.get("transcript") or ""
                self._update(jid, force=True, chunks_done=total, progress=78)
            else:
                if cancel.is_set():
                    raise InterruptedError("任务已取消")
                self._update(jid, force=True, stage="提取音轨并切分音频", progress=2)
                chunks = extract_chunks(
                    src, os.path.join(work, "chunks"), chunk_sec, duration,
                    on_progress=lambda f: self._progress(jid, 2 + 6 * f, "提取音轨并切分音频"),
                    cancel_event=cancel,
                )
                if len(chunks) != total:
                    total = len(chunks)
                    self._update(jid, force=True, chunks_total=total)

                segments, transcript = self._transcribe(jid, chunks, chunk_sec, asr_cfg, cancel)

            if cancel.is_set():
                raise InterruptedError("任务已取消")

            llm_cfg = self.config.get("llm")
            summary = ""
            summary_error = ""
            if llm_cfg.get("api_key"):
                self._update(jid, force=True, status="summarizing", stage="生成会议纪要", progress=80)
                try:
                    summary = summarize(
                        segments, transcript,
                        {
                            "title": job["title"],
                            "recorded_at": job.get("recorded_at") or "",
                            "duration_text": fmt_hms(duration),
                        },
                        llm_cfg,
                        on_progress=lambda f, s: self._progress(jid, 80 + 19 * f, s),
                        is_canceled=cancel.is_set,
                    )
                except InterruptedError:
                    raise
                except LLMError as e:
                    summary_error = f"纪要生成失败：{e}"
            else:
                summary_error = "未配置大模型 API Key，转写已完成；请在「设置」中填写后可生成纪要"

            self._update(
                jid, force=True,
                status="done", stage="完成", progress=100,
                summary=summary, summary_error=summary_error,
                finished_at=_now_iso(),
            )
        except InterruptedError:
            self._update(jid, force=True, status="canceled", stage="已取消",
                         finished_at=_now_iso())
        except Exception as e:  # noqa: BLE001
            self._update(jid, force=True, status="failed", stage="失败",
                         error=str(e), finished_at=_now_iso())
        finally:
            self._cleanup_audio(jid)

    def _transcribe(self, jid: str, chunks: List[str], chunk_sec: int,
                    asr_cfg: dict, cancel: threading.Event):
        client = ASRClient(asr_cfg)
        total = len(chunks)
        conc = max(1, min(int(asr_cfg.get("concurrency") or 3), 6, total))
        seg_dir = os.path.join(self._job_dir(jid), "work", "segments")
        os.makedirs(seg_dir, exist_ok=True)
        results: Dict[int, List[dict]] = {}
        lock = threading.Lock()
        done_count = 0

        def cache_file(idx: int) -> str:
            return os.path.join(seg_dir, f"{idx:04d}.json")

        def work(idx: int):
            if cancel.is_set():
                raise InterruptedError("任务已取消")
            cf = cache_file(idx)
            if os.path.isfile(cf):
                try:
                    with open(cf, "r", encoding="utf-8") as f:
                        return idx, json.load(f)
                except Exception:
                    pass
            segs = client.transcribe(chunks[idx], idx * chunk_sec, chunk_sec)
            tmp = cf + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(segs, f, ensure_ascii=False)
            os.replace(tmp, cf)
            return idx, segs

        self._update(jid, force=True, status="transcribing", stage=f"转写中 0/{total}", progress=8)
        pool = ThreadPoolExecutor(max_workers=conc)
        try:
            futures = {pool.submit(work, i): i for i in range(total)}
            for fut in as_completed(futures):
                if cancel.is_set():
                    raise InterruptedError("任务已取消")
                try:
                    idx, segs = fut.result()
                except InterruptedError:
                    raise
                except Exception as e:  # noqa: BLE001
                    raise RuntimeError(
                        f"第 {futures[fut] + 1}/{total} 个音频分片转写失败：{e}"
                    ) from e
                with lock:
                    results[idx] = segs
                    done_count += 1
                    cur = done_count
                self._update(jid, progress=8 + 70 * cur / total,
                             stage=f"转写中 {cur}/{total}", chunks_done=cur)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

        segments: List[dict] = []
        for i in range(total):
            segments.extend(results.get(i, []))
        transcript = "\n".join(s["text"] for s in segments)
        word_count = len(transcript.replace("\n", ""))
        self._update(jid, force=True, segments=segments, transcript=transcript,
                     word_count=word_count, chunks_done=total,
                     chunks_failed=total - len(results), progress=78)
        return segments, transcript

    def _run_summary_only(self, jid: str) -> None:
        cancel = self._cancels.get(jid) or threading.Event()
        try:
            job = self.get(jid)
            if not job:
                return
            llm_cfg = self.config.get("llm")
            if not llm_cfg.get("api_key"):
                raise RuntimeError("尚未配置大模型 API Key，请先到「设置」中填写")
            self._update(jid, force=True, status="summarizing", stage="生成会议纪要",
                         progress=5)
            summary = summarize(
                (job.get("segments") or None) if not job.get("edited") else None,
                job.get("transcript") or "",
                {
                    "title": job["title"],
                    "recorded_at": job.get("recorded_at") or "",
                    "duration_text": fmt_hms(job.get("duration") or 0),
                },
                llm_cfg,
                on_progress=lambda f, s: self._progress(jid, 5 + 94 * f, s),
                is_canceled=cancel.is_set,
            )
            self._update(jid, force=True, status="done", stage="完成", progress=100,
                         summary=summary, summary_error="", finished_at=_now_iso())
        except InterruptedError:
            self._update(jid, force=True, status="canceled", stage="已取消",
                         finished_at=_now_iso())
        except Exception as e:  # noqa: BLE001
            self._update(jid, force=True, status="failed", stage="失败",
                         error=str(e), finished_at=_now_iso())

    def _cleanup_audio(self, jid: str) -> None:
        """转写完成后删除中间音频分片，节省磁盘。"""
        chunk_dir = os.path.join(self._job_dir(jid), "work", "chunks")
        shutil.rmtree(chunk_dir, ignore_errors=True)
