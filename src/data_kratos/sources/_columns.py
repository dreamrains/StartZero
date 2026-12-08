"""从原始列名分配保留显式名称的稳定列 ID。"""


def column_ids(labels: list[str]) -> list[str]:
    reserved = {label for label in labels if label.strip()}
    names: list[str] = []
    used: set[str] = set()
    for position, label in enumerate(labels, 1):
        name = label
        if not label.strip() or label in used:
            stem = label if label.strip() else f"column_{position}"
            name = stem
            suffix = 2
            while name in reserved or name in used:
                name = f"{stem}_{suffix}"
                suffix += 1
        names.append(name)
        used.add(name)
    return names
