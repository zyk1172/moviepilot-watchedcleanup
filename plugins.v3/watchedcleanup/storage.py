"""只允许逐个解除已确认的本地媒体库目录项。"""

import os
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

VIDEO = frozenset(
    [
        ".mkv",
        ".mp4",
        ".avi",
        ".mov",
        ".m4v",
        ".wmv",
        ".flv",
        ".ts",
        ".m2ts",
        ".mpg",
        ".mpeg",
        ".webm",
        ".rmvb",
        ".m2v",
        ".asf",
        ".vob",
        ".ogm",
    ]
)


class Blocked(Exception):
    """可安全展示给管理员的停止原因。"""


def absolute(value):
    if not isinstance(value, str) or not value.startswith("/") or value.startswith("//") or "\0" in value:
        raise Blocked("路径必须是本地绝对路径")
    path = Path(value)
    if ".." in path.parts or path == Path("/"):
        raise Blocked("禁止根目录或路径越界")
    return path


def mappings(text):
    result = {}
    for line in (text or "").splitlines():
        if not line.strip():
            continue
        left, sep, right = line.partition("=>")
        if not sep or "=>" in right:
            raise Blocked("路径映射应为 Plex目录 => MP目录")
        source = absolute(left.strip())
        if source in result:
            raise Blocked("Plex 映射目录重复")
        result[source] = absolute(right.strip())
    return sorted(result.items(), key=lambda pair: len(pair[0].parts), reverse=True)


def translate(value, rules):
    path = absolute(value)
    for source, target in rules:
        if path.is_relative_to(source):
            return str(target / path.relative_to(source))
    return str(path)


@contextmanager
def directory(path):
    """逐层打开目录，拒绝跟随任意一层符号链接。"""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    try:
        for name in path.parts[1:]:
            child = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Volume:
    root: str
    device: int
    inode: int
    total: int
    free: int

    @property
    def identity(self):
        return self.device, self.inode

    def over(self, limit):
        return (self.total - self.free) * 100 > limit * self.total


def measure(root):
    path = absolute(root)
    with directory(path) as fd:
        info = os.fstat(fd)
        fs = os.fstatvfs(fd)
    if fs.f_blocks <= 0 or fs.f_frsize <= 0 or not 0 <= fs.f_bavail <= fs.f_blocks:
        raise Blocked("卷容量未知")
    return Volume(str(path), info.st_dev, info.st_ino, fs.f_blocks * fs.f_frsize, fs.f_bavail * fs.f_frsize)


def volumes(roots):
    result, unavailable = {}, []
    for root in sorted(set(roots)):
        try:
            volume = measure(root)
            result[volume.root] = volume
        except OSError, Blocked:
            unavailable.append(root)
    return result, unavailable


def disk_rows(mounts, limit):
    groups = {}
    for volume in mounts.values():
        row = groups.setdefault(
            str(volume.device),
            {
                "roots": [],
                "device": volume.device,
                "total": volume.total,
                "free": volume.free,
                "percent": round(100 * (volume.total - volume.free) / volume.total, 2),
                "over": limit is not None and volume.over(limit),
            },
        )
        row["roots"].append(volume.root)
    return list(groups.values())


def root_for(path, mounts):
    matches = [root for root in mounts if path.is_relative_to(root)]
    if not matches:
        raise Blocked("文件不在所选媒体库")
    return mounts[max(matches, key=len)]


def fingerprint(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns]


def inspect_file(record, mounts, downloads, *, expected=None, remove=False):
    """删除前重新打开父目录，核实卷、文件身份和原件边界。"""
    path = absolute(record.dest)
    volume = root_for(path, mounts)
    if path.suffix.lower() not in VIDEO or path == Path(volume.root):
        raise Blocked("不是支持的剧集视频")
    if any(path.is_relative_to(root) for root in downloads):
        raise Blocked("目标落在下载目录")
    if record.src == str(path) or not record.src:
        raise Blocked("无法区分原件与库文件")
    if measure(volume.root).identity != volume.identity:
        raise Blocked("媒体库挂载已变化")
    with directory(path.parent) as fd:
        item = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        if not stat.S_ISREG(item.st_mode) or item.st_dev != volume.device:
            raise Blocked("文件类型或所在磁盘不符")
        if record.local_source:
            source = absolute(record.src)
            if source == path:
                raise Blocked("目标路径与下载原件相同")
            try:
                src = source.stat()
            except FileNotFoundError:
                src = None
            # 硬链接可以解除。两个路径映射到同一目录项时必须拒绝。
            if (
                src
                and os.path.samestat(src, item)
                and (
                    item.st_nlink < 2
                    or (source.name == path.name and os.path.samestat(source.parent.stat(), os.fstat(fd)))
                )
            ):
                raise Blocked("目标与原件是同一个目录项")
        stamp = fingerprint(item)
        if expected is not None and stamp != expected:
            raise Blocked("文件已被替换或修改")
        if remove:
            if (
                expected is None
                or fingerprint(os.stat(path.name, dir_fd=fd, follow_symlinks=False)) != expected
            ):
                raise Blocked("删除前文件身份发生变化")
            os.unlink(path.name, dir_fd=fd)
            try:
                os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Blocked("删除后目标仍存在")
        return stamp, item.st_nlink, volume
