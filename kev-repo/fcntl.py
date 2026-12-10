"""fcntl 的 Windows 兼容 shim。

kev/suite.py 用 fcntl.flock 做文件锁，但 fcntl 是 Unix 专有模块。
Windows 上用 msvcrt.locking 近似实现，语义足够（只用于串行化写文件）。
"""

try:
    import fcntl  # noqa: F401  Unix 上直接用真的
except ImportError:
    import msvcrt
    import types

    LOCK_EX = 2
    LOCK_SH = 1
    LOCK_NB = 4
    LOCK_UN = 8

    def _lock(fd, op):
        # msvcrt.locking 只支持独占锁，且需要指定长度
        try:
            if op & LOCK_UN:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            elif op & LOCK_NB:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
        except OSError:
            # 锁失败不该让程序崩——kev 只用它避免并发写
            pass

    fcntl = types.ModuleType("fcntl")
    fcntl.LOCK_EX = LOCK_EX
    fcntl.LOCK_SH = LOCK_SH
    fcntl.LOCK_NB = LOCK_NB
    fcntl.LOCK_UN = LOCK_UN
    fcntl.flock = _lock

    import sys

    sys.modules["fcntl"] = fcntl
