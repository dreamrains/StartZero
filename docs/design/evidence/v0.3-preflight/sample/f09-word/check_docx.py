"""Check the saved, unedited Word paste against the synthetic answer. Uses the standard library."""

from hashlib import sha256
from pathlib import Path
from posixpath import join, normpath
import sys
from xml.etree import ElementTree as ET
from zipfile import ZipFile


NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
}


def text(node):
    return "".join(t.text or "" for t in node.findall(".//w:t", NS))


def verify(path):
    with ZipFile(path) as archive:
        body = ET.fromstring(archive.read("word/document.xml")).find("w:body", NS)
        table, = body.findall("w:tbl", NS)
        rows = [[text(c) for c in row.findall("w:tc", NS)] for row in table.findall("w:tr", NS)]
        expected = [["日序", "订单量（笔）", "收入（元）"]]
        for day in range(1, 73):
            count = 12 + (7 * day) % 19
            expected.append([f"{day:03}", str(count), str(count * (20 + day % 6))])
        assert rows == expected, "表头、顺序或单元格值不匹配"

        relationships = ET.fromstring(archive.read("word/_rels/document.xml.rels"))
        by_id = {rel.get("Id"): rel for rel in relationships}
        sequence, hashes = [], []
        for block in body:
            if block is table:
                sequence.append("TABLE")
            for blip in block.findall(".//a:blip", NS):
                rel = by_id[blip.attrib[f"{{{NS['r']}}}embed"]]
                assert rel.get("Type").endswith("/image") and rel.get("TargetMode") != "External"
                assert f"{{{NS['r']}}}link" not in blip.attrib
                data = archive.read(normpath(join("word", rel.attrib["Target"])))
                assert data.startswith(b"\x89PNG\r\n\x1a\n")
                hashes.append(sha256(data).hexdigest())
                sequence.append("PNG")
            if block is not table and text(block):
                sequence.append(text(block))
        assert sequence == [
            "每日订单与收入", "本答复汇总 72 天的合成订单。统计单位为笔和元。",
            "PNG", "图一　每日订单量（笔）", "每日明细", "TABLE", "PNG",
            "图二　每十二天收入合计（元）", "口径说明：金额按合成订单逐日汇总。",
        ], "答复内容或图表顺序不匹配"
        assert len(set(hashes)) == 2, "图像重复"
        print("72 x 3 cells, header, body order and two distinct embedded PNGs verified.")
        print(*hashes, sep="\n")


if __name__ == "__main__":
    verify(Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("pasted.docx"))
