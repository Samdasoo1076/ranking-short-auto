"""프로세스 공용 런타임 상태.

렌더는 CPU 를 오래 쓰기 때문에 웹 UI 요청과 디스코드 봇 요청이 동시에 돌면
1.5 vCPU 짜리 무료 서버가 금방 스래싱에 빠진다. 두 진입점이 **같은 락**을 써서
한 번에 한 편만 렌더하도록 한다.
"""
from __future__ import annotations

import threading

RENDER_LOCK = threading.Semaphore(1)

__all__ = ["RENDER_LOCK"]
