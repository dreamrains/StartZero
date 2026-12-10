"""Create an on-demand ZIP from authorized, stored material."""

from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from data_kratos.contracts.codec import encode
from data_kratos.contracts.errors import Conflict, ExportFailed
from data_kratos.evidence.read_api import reproduction_current, reproduction_materials


def build(store, session_id, answer_id, selected, include_files):
    for _ in range(2):
        manifest, files, scope = reproduction_materials(store, session_id, answer_id, selected, include_files)
        buffer = BytesIO()
        try:
            with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
                archive.writestr("manifest.json", encode(manifest))
                for name, data in files.items():
                    archive.writestr(name, data)
        except (OSError, RuntimeError, ValueError) as error:
            raise ExportFailed(f"复现包生成失败（{type(error).__name__}）") from error
        if reproduction_current(store, session_id, answer_id, scope):
            return {"filename": f"{answer_id}-reproduction.zip", "media_type": "application/zip", "data": buffer.getvalue()}
    raise Conflict("材料授权或完整性在准备时变化，请重新获取复现包")
