import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class JobState:
    id: str
    kind: str
    status: str = "running"  # "running" | "done" | "error"
    logs: list[str] = field(default_factory=list)
    result: Any = None
    error: str | None = None
    started_at: float = field(default_factory=time.time)
    finished_at: float | None = None


class JobManager:
    """Gerenciador thread-safe de tarefas em background com log incremental."""

    def __init__(self, max_jobs: int = 50):
        self._lock = threading.Lock()
        self._jobs: dict[str, JobState] = {}
        self._order: list[str] = []
        self._max_jobs = max_jobs

    def start_job(
        self,
        kind: str,
        fn: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> str:
        job_id = uuid.uuid4().hex[:12]
        state = JobState(id=job_id, kind=kind)

        with self._lock:
            self._jobs[job_id] = state
            self._order.append(job_id)
            while len(self._order) > self._max_jobs:
                oldest = self._order.pop(0)
                if oldest in self._jobs and self._jobs[oldest].status != "running":
                    del self._jobs[oldest]

        def log_cb(line: str) -> None:
            text = str(line).rstrip("\r\n")
            if not text:
                return
            with self._lock:
                state.logs.append(text)

        def _runner() -> None:
            try:
                res = fn(*args, log_cb=log_cb, **kwargs)
                with self._lock:
                    state.result = res
                    state.status = "done"
                    state.finished_at = time.time()
            except Exception as exc:
                with self._lock:
                    state.error = str(exc)
                    state.logs.append(f"[ERRO] {exc}")
                    state.status = "error"
                    state.finished_at = time.time()

        t = threading.Thread(target=_runner, name=f"job-{kind}-{job_id}", daemon=True)
        t.start()
        return job_id

    def get_job(self, job_id: str, after: int = 0) -> dict | None:
        with self._lock:
            state = self._jobs.get(job_id)
            if state is None:
                return None
            safe_after = max(0, min(after, len(state.logs)))
            return {
                "id": state.id,
                "kind": state.kind,
                "status": state.status,
                "logs": state.logs[safe_after:],
                "total_logs": len(state.logs),
                "result": state.result,
                "error": state.error,
                "started_at": state.started_at,
                "finished_at": state.finished_at,
            }

    def list_jobs(self) -> list[dict]:
        with self._lock:
            out = []
            for jid in reversed(self._order):
                st = self._jobs.get(jid)
                if not st:
                    continue
                out.append(
                    {
                        "id": st.id,
                        "kind": st.kind,
                        "status": st.status,
                        "total_logs": len(st.logs),
                        "error": st.error,
                        "started_at": st.started_at,
                        "finished_at": st.finished_at,
                    }
                )
            return out
