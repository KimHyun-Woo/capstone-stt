from pathlib import Path

import portalocker


class WorkerAlreadyRunning(RuntimeError):
    pass


class WorkerLock:
    def __init__(self, data_dir: Path):
        self.lock = portalocker.Lock(
            str(data_dir / "runtime" / "worker.lock"),
            mode="a+b",
            timeout=0,
            flags=portalocker.LOCK_EX | portalocker.LOCK_NB,
        )

    def acquire(self) -> None:
        try:
            self.lock.acquire()
        except portalocker.exceptions.LockException as exc:
            raise WorkerAlreadyRunning("같은 저장소의 워커가 이미 실행 중입니다.") from exc

    def release(self) -> None:
        self.lock.release()


def worker_is_locked(data_dir: Path) -> bool:
    lock = WorkerLock(data_dir)
    try:
        lock.acquire()
    except WorkerAlreadyRunning:
        return True
    else:
        lock.release()
        return False
