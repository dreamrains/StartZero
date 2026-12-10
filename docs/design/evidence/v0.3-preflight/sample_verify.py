"""Verify movable Markdown bundle and physical PDF pages; use packaged Python with pypdf and PIL."""
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED
from tempfile import TemporaryDirectory
from hashlib import sha256
import json
import re
from pypdf import PdfReader
import pypdfium2 as pdfium
from PIL import Image

base=Path(__file__).resolve().parent
run=base.parents[3]/'.runtime/v03-p-dec09'
out=base/'sample'
src=run/'report/markdown'
with ZipFile(out/'markdown.zip','w',ZIP_DEFLATED) as z:
    for name in ['report.md','images/trend.png']:z.write(src/name,name)
with TemporaryDirectory() as temp, ZipFile(out/'markdown.zip') as z:
    z.extractall(temp)
    md=(Path(temp)/'report.md').read_text(encoding='utf8')
    img=Path(temp)/re.search(r'!\[.*?\]\(([^)]+)\)',md).group(1)
    assert Image.open(img).size==(1024,370)
    assert len([line for line in md.splitlines() if line.startswith('|')])==62
pdf=PdfReader(out/'report.pdf')
pages=[]
for page in pdf.pages:
    t=page.extract_text()
    dates=re.findall(r'2026-\d{2}-\d{2}',t)
    assert '情景 9' in t and 'amount' in t
    pages.append({'first':dates[0],'last':dates[-1],'rows':len(dates),'width':float(page.mediabox.width),'height':float(page.mediabox.height)})
combined=''.join(p.extract_text() for p in pdf.pages)
assert sum(p['rows'] for p in pages)==60 and '无法核算利润' in combined and combined.rstrip().endswith('540')
selections=[]
with pdfium.PdfDocument(out/'report.pdf') as document:
    for index,phrase in [(0,'无法核算利润'),(1,'2026-02-11'),(2,'540')]:
        page=document[index]
        textpage=page.get_textpage()
        try:
            finder=textpage.search(phrase)
            hit=finder.get_next()
            assert hit and textpage.get_text_range(*hit)==phrase
            selections.append({'page':index+1,'index':hit[0],'length':hit[1],'selected_text':phrase})
        finally:
            textpage.close()
            page.close()
fonts=sorted({f.get_object()['/BaseFont'] for p in pdf.pages for f in p['/Resources']['/Font'].get_object().values()})
from_html=json.loads((run/'render.json').read_text(encoding='utf8'))
report={**from_html,'pdf_pages':pages,'fonts':fonts,'pdf_text':{'has_chinese_limit':True,'final_numeric_cell':540,'pdfium_search_and_selection':selections},'relocated_zip_image':True,'files':{f.name:{'size':f.stat().st_size,'sha256':sha256(f.read_bytes()).hexdigest()} for f in out.iterdir() if f.is_file()}}
(run/'sample-check.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf8')
