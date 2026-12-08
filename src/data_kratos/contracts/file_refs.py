"""文件引用定位登记对象；逻辑路径只用于展示和匹配。"""

from data_kratos.contracts.errors import Invalid


def logical_path(value: str, field: str) -> str:
    if not isinstance(value, str) or not value or any(ord(char) < 32 for char in value):
        raise Invalid("须提供相对逻辑路径", [field])
    relative = value.replace("\\", "/")
    parts = relative.split("/")
    if relative.startswith("/") or ":" in relative or ".." in parts:
        raise Invalid("逻辑路径不能是绝对路径、驱动器、共享路径或含上级目录", [field])
    normalized = "/".join(part for part in parts if part not in ("", "."))
    if not normalized:
        raise Invalid("须提供相对逻辑路径", [field])
    return normalized


def file_ref(kind: str, identity: str) -> str:
    return f"file:{kind}:{identity}"


def split_file_ref(ref: str) -> tuple[str, str]:
    if isinstance(ref, str):
        kind, separator, identity = ref.removeprefix("file:").partition(":")
        if (ref.startswith("file:") and separator and kind in ("source", "result", "upload", "method")
                and identity and not any(char in identity for char in "/\\") and identity not in (".", "..")
                and not any(ord(char) < 32 for char in identity)):
            return kind, identity
    raise Invalid("ref 须为已登记的精确文件引用", ["ref"])
