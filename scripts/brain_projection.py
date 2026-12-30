from pathlib import Path
import os,stat
LOCK='.external-brain-projection.lock'
class ProjectionError(Exception):
    """仅携带错误代码和相对路径，避免输出文件正文。"""

    def __init__(self, code: str, path: str = ""):
        self.code, self.path = code, path
        super().__init__(code)

def _is_link(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))

def _parents(target: Path, home: Path) -> None:
    try:
        relative = target.relative_to(home)
    except ValueError as error:
        raise ProjectionError("path_outside_home") from error
    current = home
    for component in (None, *relative.parts[:-1]):
        if component is not None:
            current = current / component
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if _is_link(info) or not stat.S_ISDIR(info.st_mode):
            raise ProjectionError("unsafe_parent", str(current.relative_to(home)))

def _acquire_lock(path: Path):
    """返回持锁文件句柄；关闭或进程退出释放锁，不以文件存在判断忙碌。

固定锁文件必须保留，以免 unlink 后并发进程锁住不同 inode。已存在的内容
不修改（也兼容旧版本留下的 PID 文本）；空文件只补一个锁定字节。
"""
    _parents(path, path.parent)
    try:
        before = path.lstat()
        if _is_link(before) or not stat.S_ISREG(before.st_mode):
            raise ProjectionError("unsafe_link", LOCK)
    except FileNotFoundError:
        pass
    fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    stream = os.fdopen(fd, "r+b", buffering=0)
    try:
        opened, current = os.fstat(stream.fileno()), path.lstat()
        if (_is_link(current) or not stat.S_ISREG(current.st_mode)
                or (opened.st_dev, opened.st_ino) != (current.st_dev, current.st_ino)):
            raise ProjectionError("unsafe_link", LOCK)
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (OSError, BlockingIOError) as error:
            raise ProjectionError("projection_busy", LOCK) from error
        # Windows 可以锁定 EOF 后字节，先获得 OS 锁再初始化，避免初始化竞争。
        if os.fstat(stream.fileno()).st_size == 0:
            stream.write(b"\0")
        return stream
    except BaseException:
        stream.close()
        raise
