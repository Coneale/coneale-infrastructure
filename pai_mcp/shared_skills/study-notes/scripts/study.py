#!/usr/bin/env python3
"""Owner-local study workspace. No model, network, cloud or credential access."""
from __future__ import annotations
import base64, hashlib, json, os, re, shutil, subprocess, sys, uuid, zipfile, fcntl
from pathlib import Path
import xml.etree.ElementTree as ET
import pymupdf as pdf

ROOT = Path.home() / "study-notes"
MAX_FILE = 150 * 1024**2
MAX_PAGES = 300
MAX_TEXT = 10000
ID = re.compile(r"^[a-f0-9]{32}$")
REF = re.compile(r"\[\[source:(s\d+):p(\d+)\]\]")
IMAGE = re.compile(r"!\[[^\]\n]*\]\(([^)\n]+)\)")
CAPTION = re.compile(r"^\s*(?:fig(?:ure)?\.?|diagram)\s*\d", re.I)

def require(ok, message):
    if not ok: raise ValueError(message)

def safe(root, name):
    require(isinstance(name,str) and name and len(name)<=300, "Invalid path")
    rel=Path(name)
    require(not rel.is_absolute() and ".." not in rel.parts, "Path must be relative")
    p=root/rel
    require(p.resolve().is_relative_to(root.resolve()) and not any(x.is_symlink() for x in [p,*p.parents] if x.is_relative_to(root)), "Unsafe path")
    return p

def setup():
    require(not ROOT.is_symlink(),"Unsafe study root")
    for p in [ROOT, ROOT/"inbox", ROOT/"jobs"]:
        p.mkdir(mode=0o700,parents=True,exist_ok=True)
        require(not p.is_symlink(),"Unsafe study directory")

def read_json(p): return json.loads(p.read_text(encoding="utf-8"))
def write_json(p,obj):
    temp=p.with_name(p.name+"."+uuid.uuid4().hex+".tmp")
    temp.write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding="utf-8")
    os.replace(temp,p)

def digest(p):
    h=hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda:f.read(1024*1024),b""): h.update(b)
    return h.hexdigest()

def file_entry(name):
    p=safe(ROOT/"inbox",name)
    require(p.is_file() and p.stat().st_size<=MAX_FILE,"Missing or oversized source")
    require(p.suffix.lower() in {".pdf",".pptx",".docx",".md",".txt"},"Unsupported resource type")
    return p

def job(j):
    require(isinstance(j,str) and ID.fullmatch(j),"Invalid job ID")
    d=safe(ROOT/"jobs",j)
    require((d/"manifest.json").is_file(),"Unknown or incomplete job")
    return d,read_json(d/"manifest.json")

def source(d,m,s):
    x=next((x for x in m["sources"] if x["id"]==s),None)
    require(x is not None,"Unknown source")
    return x,safe(d,x["snapshot"])

def page_ok(s,n):
    require(type(n)==int and n in s["pages"],"Page outside selected source range")

def bounded_text(text, offset=0, limit=MAX_TEXT):
    require(type(offset)==int and 0<=offset<=10000000 and type(limit)==int and 1<=limit<=MAX_TEXT,"Invalid pagination")
    chunk=text[offset:offset+limit].encode("utf-8")[:16000].decode("utf-8",errors="ignore")
    end=offset+len(chunk)
    return {"text":chunk,"next_offset":end if end<len(text) else None,"total_chars":len(text)}

def doc_texts(p):
    if p.suffix.lower() in {".txt",".md"}:
        require(p.stat().st_size<=2*1024**2,"Text resource exceeds limit")
        return [p.read_text(encoding="utf-8")]
    with zipfile.ZipFile(p) as z:
        if p.suffix.lower()==".docx": names=["word/document.xml"]
        else:
            names=sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml",n)), key=lambda n:int(re.search(r"(\d+)\.xml",n).group(1)))
        require(0<len(names)<=500,"Empty or oversized Office document")
        texts=[]
        for n in names:
            require(z.getinfo(n).file_size<=4*1024**2,"Oversized XML")
            root=ET.fromstring(z.read(n))
            texts.append("\n".join(e.text or "" for e in root.iter() if e.tag.endswith("}t")))
        return texts

def inspect_resource(name, first=1, count=8):
    p=file_entry(name)
    require(type(first)==int and first>=1 and type(count)==int and 1<=count<=12,"Invalid preview range")
    if p.suffix.lower()==".pdf":
        with pdf.open(p) as doc:
            require(not doc.needs_pass,"Encrypted PDF")
            out=[]
            for i in range(first-1,min(first-1+count,len(doc))):
                pg=doc[i]; blocks=pg.get_text("blocks",sort=True)
                footer=[b[4].strip() for b in blocks if b[1]>pg.rect.height*.86 and b[4].strip()][:5]
                out.append({"page":i+1,"label":pg.get_label() or None,"text_preview":pg.get_text(sort=True)[:750],"footer_candidates":footer})
            return {"name":name,"page_count":len(doc),"has_page_labels":bool(doc.get_page_labels()),"pages":out}
    texts=doc_texts(p)
    return {"name":name,"page_count":len(texts),"pages":[{"page":i+1,"text_preview":t[:1000]} for i,t in enumerate(texts) if first-1<=i<first-1+count]}

def select_pages(doc,entry,n):
    a=entry.get("first"); b=entry.get("last")
    require((a is None)==(b is None),"Specify both first and last")
    if a is None:return list(range(1,n+1))
    require(type(a)==int and type(b)==int and 1<=a<=b,"Invalid range")
    if entry.get("numbering","pdf")=="printed":
        require(doc is not None,"Printed range applies only to PDFs")
        if entry.get("printed_anchor") is not None:
            anchor=entry["printed_anchor"]
            require(isinstance(anchor,list) and len(anchor)==2 and all(type(v)==int and v>=1 for v in anchor),"Anchor must be [printed page, physical PDF page]")
            a,b=a+anchor[1]-anchor[0],b+anchor[1]-anchor[0]
        else:
            labels={}
            for i,pg in enumerate(doc):
                lab=pg.get_label()
                if lab:labels.setdefault(lab,[]).append(i+1)
            require(len(labels.get(str(a),[]))==1 and len(labels.get(str(b),[]))==1,"Printed numbering ambiguous; inspect pages and supply verified anchor")
            a,b=labels[str(a)][0],labels[str(b)][0]
    else:require(entry.get("numbering","pdf")=="pdf","Unknown numbering")
    require(1<=a<=b<=n,"Page range outside resource")
    return list(range(a,b+1))

def origin(entry):
    o=entry.get("origin",{"type":"manual"})
    require(isinstance(o,dict) and o.get("type") in {"manual","beeper"},"Unknown source origin")
    if o["type"]=="manual":return {"type":"manual"}
    allow=ROOT/"allowed-groups.json"
    require(allow.is_file() and not allow.is_symlink(),"Beeper adapter not configured; use manual input")
    groups=read_json(allow); group=o.get("group_id")
    require(isinstance(groups,list) and isinstance(group,str) and group in groups,"Beeper group not allowlisted")
    require(isinstance(o.get("attachment_id"),str) and 0<len(o["attachment_id"])<=200,"Attachment ID required")
    return {"type":"beeper","group_id":group,"attachment_id":o["attachment_id"]}

def _prepare(title,topics,sources,j):
    require(isinstance(title,str) and 0<len(title)<=160,"Invalid title")
    require(isinstance(topics,list) and 1<=len(topics)<=60 and all(isinstance(t,str) and 0<len(t)<=250 and "\n" not in t for t in topics),"Supply exact syllabus topic names")
    require(len(set(topics))==len(topics),"Duplicate syllabus topic")
    require(isinstance(sources,list) and 1<=len(sources)<=30,"Supply source list")
    d=ROOT/"jobs"/j; d.mkdir(mode=0o700)
    for n in ["sources","slices","text","images","sections"]: (d/n).mkdir()
    manifest={"version":1,"job_id":j,"title":title,"topics":topics,"sources":[],"duplicates":[],"figures":{},"prompt_status":"reconstructed-v1","revision":0}
    seen=set(); total=0
    require(sum(file_entry(e["file"]).stat().st_size for e in sources)<=512*1024**2,"Source set exceeds 512 MiB")
    for entry in sources:
        p=file_entry(entry["file"]); role=entry.get("role")
        require(role in {"syllabus","textbook","faculty"},"Only syllabus, textbook and faculty resources")
        provenance=origin(entry); sha=digest(p)
        dedup=(sha,role,entry.get("first"),entry.get("last"),entry.get("numbering"),str(entry.get("printed_anchor")))
        if dedup in seen:manifest["duplicates"].append(entry["file"]);continue
        seen.add(dedup)
        sid="s"+str(len(manifest["sources"])+1).zfill(2); snap=d/"sources"/(sid+p.suffix.lower())
        shutil.copyfile(p,snap); require(digest(snap)==sha,"Source changed during copy")
        labels={}; scanned=[]
        if snap.suffix==".pdf":
            with pdf.open(snap) as doc:
                require(not doc.needs_pass,"Encrypted PDF")
                pages=select_pages(doc,entry,len(doc));total+=len(pages);require(total<=MAX_PAGES,"Too many selected pages; split module input")
                out=pdf.open();out.insert_pdf(doc,from_page=pages[0]-1,to_page=pages[-1]-1);out.save(d/"slices"/(sid+".pdf"));out.close()
                for n in pages:
                    pg=doc[n-1];t=pg.get_text(sort=True);labels[str(n)]=pg.get_label() or str(n)
                    if not t.strip():scanned.append(n)
                    (d/"text"/f"{sid}-p{n}.txt").write_text(t,encoding="utf-8")
        else:
            texts=doc_texts(snap);pages=select_pages(None,entry,len(texts));total+=len(pages);require(total<=MAX_PAGES,"Too many selected pages")
            for n in pages:(d/"text"/f"{sid}-p{n}.txt").write_text(texts[n-1],encoding="utf-8")
        manifest["sources"].append({"id":sid,"name":entry["file"],"role":role,"sha256":sha,"snapshot":str(snap.relative_to(d)),"pages":pages,"labels":labels,"scanned":scanned,"origin":provenance})
    require(any(x["role"]=="textbook" for x in manifest["sources"]),"Textbook required")
    require(any(x["role"]=="syllabus" for x in manifest["sources"]),"Syllabus required")
    write_json(d/"manifest.json",manifest)
    return status(j)

def prepare(title,topics,sources):
    j=uuid.uuid4().hex
    d=ROOT/"jobs"/j
    try:
        return _prepare(title,topics,sources,j)
    except Exception:
        if d.is_dir() and not d.is_symlink() and not (d/"manifest.json").exists():
            shutil.rmtree(d)
        raise

def status(job_id,figure_offset=0,figure_limit=20):
    d,m=job(job_id)
    require(type(figure_offset)==int and 0<=figure_offset<=150 and type(figure_limit)==int and 1<=figure_limit<=25,"Invalid figure pagination")
    fig=list(m["figures"].items()); end=figure_offset+figure_limit
    return {"job_id":job_id,"title":m["title"],"topics":m["topics"],"sources":m["sources"],"duplicates":m["duplicates"],"figures":dict(fig[figure_offset:end]),"figure_count":len(fig),"figure_next_offset":end if end<len(fig) else None,"sections":[i for i in range(1,len(m["topics"])+1) if (d/"sections"/f"{i}.md").exists()],"prompt_status":m["prompt_status"],"package_ready":(d/"notes.zip").exists() and m.get("packaged_revision")==m["revision"]}

def read_page(job_id,source_id,page,offset=0,limit=MAX_TEXT):
    d,m=job(job_id);s,p=source(d,m,source_id);page_ok(s,page)
    t=(d/"text"/f"{source_id}-p{page}.txt").read_text(encoding="utf-8")
    return {"source_id":source_id,"source_name":s["name"],"page":page,"printed_label":s["labels"].get(str(page)),"citation":f"[[source:{source_id}:p{page}]]","needs_ocr":page in s["scanned"],**bounded_text(t,offset,limit)}

def open_page(d,m,source_id,page):
    s,p=source(d,m,source_id);page_ok(s,page);require(p.suffix==".pdf","PDF page required")
    doc=pdf.open(p);return doc,doc[page-1]

def office_media(p,page):
    """Resolve only images actually referenced by the selected document/slide."""
    import posixpath
    with zipfile.ZipFile(p) as z:
        if p.suffix==".docx":
            members=["word/document.xml"]
            prefix="word/media/"
        elif p.suffix==".pptx":
            members=sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml",n)),key=lambda n:int(re.search(r"(\d+)\.xml",n).group(1)))
            prefix="ppt/media/"
        else:raise ValueError("Office document required")
        require(1<=page<=len(members),"Invalid source page")
        member=members[page-1]
        rel=posixpath.join(posixpath.dirname(member),"_rels",posixpath.basename(member)+".rels")
        if rel not in z.namelist():return []
        def xml(name):
            require(z.getinfo(name).file_size<=4*1024**2,"Oversized Office XML")
            return ET.fromstring(z.read(name))
        used={v for elem in xml(member).iter() for k,v in elem.attrib.items() if k in ("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed","{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id")}
        result=[]

        for item in xml(rel):
            rid=item.get("Id","");target=item.get("Target","")
            if rid not in used or not item.get("Type","").endswith("/image") or item.get("TargetMode")=="External":continue
            resolved=posixpath.normpath(posixpath.join(posixpath.dirname(member),target))
            if not resolved.startswith(prefix) or resolved not in z.namelist():continue
            suffix=Path(resolved).suffix.lower()
            if suffix not in (".png",".jpeg",".jpg"):continue
            info=z.getinfo(resolved)
            if not 0<info.file_size<=12*1024**2:continue
            result.append({"kind":"office-original-raster","media_id":rid,"member":resolved,"bytes":info.file_size})
        return result[:50]

def extract_office_figure(job_id,source_id,page,media_id,caption):
    d,m=job(job_id);s,p=source(d,m,source_id);page_ok(s,page)
    require(isinstance(caption,str) and 0<len(caption)<=400,"Caption required")
    matches=[x for x in office_media(p,page) if x["media_id"]==media_id]
    require(len(matches)==1,"Unknown or ambiguous source image")
    member=matches[0]["member"]
    with zipfile.ZipFile(p) as z:raw=z.read(member)
    pix=pdf.Pixmap(raw);require(pix.width*pix.height<=24000000,"Image exceeds pixel limit")

    require(len(m["figures"])<150,"Too many figures")
    fid="fig-"+uuid.uuid4().hex[:12]
    name="images/"+fid+Path(member).suffix.lower()
    (d/name).write_bytes(raw)
    m["figures"][fid]={"source_id":source_id,"page":page,"caption":caption,"path":name,"sha256":digest(d/name),"office_member":member}
    m["revision"]+=1;write_json(d/"manifest.json",m)
    return {"id":fid,**m["figures"][fid],"markdown":f"![{caption.replace(']','')} ]({name})"}

def figures(job_id,source_id,page):
    d,m=job(job_id);s,p=source(d,m,source_id);page_ok(s,page)
    if p.suffix in (".pptx",".docx"):
        return {"page":page,"candidates":office_media(p,page),"warning":"Original embedded raster images only; slide layout, vector shapes and linked images are not rendered."}
    doc,pg=open_page(d,m,source_id,page)
    with doc:
        boxes=[]
        for v in pg.get_image_info():
            rect=pdf.Rect(v["bbox"])
            if rect.get_area()>=500:boxes.append({"kind":"embedded","bbox":list(rect)})
        try:
            for r in pg.cluster_drawings():
                if r.get_area()>=500:boxes.append({"kind":"vector-candidate","bbox":list(r)})
        except (AttributeError,ValueError):pass
        captions=[{"text":b[4].strip()[:300],"bbox":list(b[:4])} for b in pg.get_text("blocks",sort=True) if CAPTION.match(b[4])]
        return {"page":page,"width":pg.rect.width,"height":pg.rect.height,"candidates":boxes[:50],"captions":captions[:20],"warning":"Candidate boxes are not verified figure boundaries; inspect preview and include labels."}

def preview(job_id,source_id,page):
    d,m=job(job_id);doc,pg=open_page(d,m,source_id,page)
    with doc:
        for width in [640,480,320,240]:
            pix=pg.get_pixmap(matrix=pdf.Matrix(width/pg.rect.width,width/pg.rect.width),alpha=False)
            data=pix.tobytes("jpeg",jpg_quality=55)
            if len(data)<=18000:return {"mime":"image/jpeg","base64":base64.b64encode(data).decode(),"width":pix.width,"height":pix.height,"page_width":pg.rect.width,"page_height":pg.rect.height}
    raise ValueError("Preview exceeds transport limit")

def crop(job_id,source_id,page,bbox,caption):
    d,m=job(job_id);require(len(m["figures"])<150,"Too many figures in one job");doc,pg=open_page(d,m,source_id,page)
    require(isinstance(bbox,list) and len(bbox)==4 and all(type(x) in {int,float} and abs(x)<100000 for x in bbox),"Invalid crop")
    require(isinstance(caption,str) and 0<len(caption)<=400,"Caption required")
    with doc:
        r=pdf.Rect(bbox);require(r.is_valid and not r.is_empty and pg.rect.contains(r) and r.width>=5 and r.height>=5,"Invalid page region")
        scale=min(3,2400/max(r.width,r.height))
        pix=pg.get_pixmap(matrix=pdf.Matrix(scale,scale),clip=r,alpha=False)
        fid="fig-"+uuid.uuid4().hex[:12];name="images/"+fid+".png";pix.save(d/name)
    m["figures"][fid]={"source_id":source_id,"page":page,"bbox":bbox,"caption":caption,"path":name,"sha256":digest(d/name)}
    m["revision"]+=1;write_json(d/"manifest.json",m)
    return {"id":fid,**m["figures"][fid],"markdown":f"![{caption.replace(']','')} ]({name})"}

def figure_preview(job_id,figure_id):
    d,m=job(job_id)
    f=m["figures"].get(figure_id);require(f is not None,"Unknown figure")
    p=safe(d,f["path"]);require(digest(p)==f["sha256"],"Figure integrity failed")
    original=pdf.Pixmap(str(p))
    for width in [640,480,320,240]:
        target=min(width,original.width)
        pix=pdf.Pixmap(original,target,max(1,round(original.height*target/original.width))) if target<original.width else original
        data=pix.tobytes("jpeg",jpg_quality=55)
        if len(data)<=18000:return {"mime":"image/jpeg","base64":base64.b64encode(data).decode(),"width":pix.width,"height":pix.height,"source_id":f["source_id"],"page":f["page"],"caption":f["caption"]}
    raise ValueError("Figure preview exceeds transport limit")

def ocr(job_id,source_id,page):
    d,m=job(job_id);s,p=source(d,m,source_id);page_ok(s,page);require(page in s["scanned"],"OCR only for pages with no extracted text")
    doc,pg=open_page(d,m,source_id,page)
    with doc:
        pix=pg.get_pixmap(matrix=pdf.Matrix(2,2),alpha=False)
        run=subprocess.run(["tesseract","stdin","stdout","-l","eng"],input=pix.tobytes("png"),capture_output=True,timeout=45,check=True)
    t=run.stdout.decode("utf-8",errors="replace");require(t.strip(),"OCR yielded no text")
    (d/"text"/f"{source_id}-p{page}.txt").write_text(t,encoding="utf-8")
    s["scanned"].remove(page);s.setdefault("ocr_pages",[]).append(page);m["revision"]+=1;write_json(d/"manifest.json",m)
    return {"source_id":source_id,"page":page,"ocr":True,"text_preview":t[:1000],"warning":"Verify OCR against original page."}

def write_section(job_id,topic_index,markdown,append=False):
    d,m=job(job_id);require(type(topic_index)==int and 1<=topic_index<=len(m["topics"]),"Invalid topic index")
    require(isinstance(markdown,str) and 0<len(markdown)<=MAX_TEXT,"Section chunk size invalid")
    f=d/"sections"/f"{topic_index}.md"
    if append:require(f.is_file(),"No section to append")
    text=(f.read_text(encoding="utf-8")+"\n"+markdown if append else markdown).strip()+"\n"
    require(len(text)<=100000,"Section too large")
    require(text.startswith("# "+m["topics"][topic_index-1]+"\n"),"H1 must match exact syllabus title")
    f.write_text(text,encoding="utf-8");m["revision"]+=1;write_json(d/"manifest.json",m)
    return {"topic_index":topic_index,"chars":len(text)}

def validate(job_id,persist=True):
    d,m=job(job_id);issues=[];covered=[];used=set()
    valid_refs={(s["id"],n) for s in m["sources"] for n in s["pages"] if s["role"]!="syllabus"}
    figures={v["path"]:v for v in m["figures"].values()}
    for i,topic in enumerate(m["topics"],1):
        f=d/"sections"/f"{i}.md"
        if not f.is_file():issues.append(f"Missing topic {i}: {topic}");continue
        t=f.read_text(encoding="utf-8")
        hs=re.findall(r"^# (.+)$",t,re.M);refs=REF.findall(t)
        before=len(issues)
        if hs!=[topic]:issues.append(f"Topic {i}: wrong H1 sequence")
        if not refs:issues.append(f"Topic {i}: missing source citations")
        for sid,n in refs:
            if (sid,int(n)) not in valid_refs:issues.append(f"Topic {i}: invalid source citation {sid}:{n}")
        if "[[gap]]" in t:issues.append(f"Topic {i}: source gap")
        if re.search(r"<\s*img\b",t,re.I):issues.append(f"Topic {i}: HTML image not supported")
        if t.count("![") != len(IMAGE.findall(t)):issues.append(f"Topic {i}: unrecognized image syntax")
        for name in IMAGE.findall(t):
            if name not in figures or not (d/name).is_file():issues.append(f"Topic {i}: invalid figure {name}")
            else:
                v=figures[name]
                if digest(d/name)!=v["sha256"]:issues.append(f"Topic {i}: figure hash mismatch")
                used.add(name)
        if len(issues)==before:covered.append(i)
    report={"structural_pass":not issues,"covered":covered,"total_topics":len(m["topics"]),"issues":issues,"used_images":sorted(used),"semantic_review":"Required: model must verify factual support, equations, examples and figure placement; structure alone does not establish correctness."}
    if persist:write_json(d/"validation.json",report)
    return report

def package(job_id,allow_partial=False):
    d,m=job(job_id);v=validate(job_id);require(v["structural_pass"] or (allow_partial and all(x.startswith("Missing topic") or x.endswith(": source gap") for x in v["issues"])),"Structural validation failed")
    require(allow_partial or len(reviewed_topics(d,m))==len(m["topics"]),"Current source-grounded semantic review required for every topic")
    notes="\n\n".join((d/"sections"/f"{i}.md").read_text(encoding="utf-8").strip() for i in range(1,len(m["topics"])+1) if (d/"sections"/f"{i}.md").is_file())+"\n"
    require(notes.strip(),"No notes")
    # Human-readable citations, retaining provenance and exact source page.
    names={s["id"]:s["name"] for s in m["sources"]}
    notes=REF.sub(lambda x:"("+names.get(x[1],x[1])+", PDF/source page "+x[2]+")",notes)
    out=d/"notes.zip";tmp=d/"notes.zip.tmp"
    with zipfile.ZipFile(tmp,"w",compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("Notes.md",notes)
        for n in v["used_images"]:z.write(d/n,n)
    with zipfile.ZipFile(tmp) as z:require(z.testzip() is None,"ZIP integrity failed")
    os.replace(tmp,out);m["packaged_revision"]=m["revision"];write_json(d/"manifest.json",m)
    return {"job_id":job_id,"artifact":str(out),"bytes":out.stat().st_size,"sha256":digest(out),"structural_pass":v["structural_pass"],"semantic_review_recorded":len(reviewed_topics(d,m))==len(m["topics"]),"partial_requested":allow_partial,"notion_import_verified":False}

def artifact(job_id,offset=0,limit=12000):
    d,m=job(job_id);p=d/"notes.zip";require(p.is_file() and m.get("packaged_revision")==m["revision"],"Package current notes first")
    require(type(offset)==int and 0<=offset<=p.stat().st_size and type(limit)==int and 1<=limit<=12000,"Invalid artifact range")
    with p.open("rb") as f:f.seek(offset);b=f.read(limit)
    return {"base64":base64.b64encode(b).decode(),"offset":offset,"next_offset":offset+len(b) if offset+len(b)<p.stat().st_size else None,"bytes":p.stat().st_size,"sha256":digest(p)}

def list_resources():
    files=[]
    for p in sorted((ROOT/"inbox").iterdir()):
        if p.is_file() and not p.is_symlink() and p.suffix.lower() in {".pdf",".pptx",".docx",".txt",".md"}:files.append({"file":p.name,"bytes":p.stat().st_size})
    return {"inbox":str(ROOT/"inbox"),"files":files[:200],"beeper":"Oracle Beeper reads are available through scoped MCP; files must still be staged in this worker inbox before study processing"}

def get_prompt(job_id):
    d,m=job(job_id)
    p=Path(__file__).resolve().parents[1]/"reference"/"notes-prompt.md"
    original=ROOT/"owner-prompt.md"; learn=ROOT/"learn-skill.md"
    def reviewed(q, max_bytes=12000):
        return q.is_file() and not q.is_symlink() and q.stat().st_size<=max_bytes
    owner_prompt_ok=reviewed(original, max_bytes=24000)
    return {"title":m["title"],"topics":m["topics"],"prompt":original.read_text(encoding="utf-8") if owner_prompt_ok else p.read_text(encoding="utf-8"),"prompt_status":"owner-supplied" if owner_prompt_ok else m["prompt_status"],"learn_skill":learn.read_text(encoding="utf-8") if reviewed(learn) else None,"scope_override":None}

def search(job_id,query,limit=8):
    d,m=job(job_id)
    require(isinstance(query,str) and 1<=len(query)<=250 and type(limit)==int and 1<=limit<=15,"Invalid search")
    terms=[x.casefold() for x in re.findall(r"\w+",query) if len(x)>1]
    require(terms,"Search requires words")
    matches=[]
    for source in m["sources"]:
        for n in source["pages"]:
            t=(d/"text"/f"{source['id']}-p{n}.txt").read_text(encoding="utf-8")
            lower=t.casefold(); score=sum(lower.count(x) for x in terms)
            if score:
                pos=min(lower.find(x) for x in terms if x in lower)
                matches.append({"source_id":source["id"],"role":source["role"],"page":n,"score":score,"snippet":t[max(0,pos-180):pos+500]})
    return {"matches":sorted(matches,key=lambda x:(-x["score"],{"textbook":0,"faculty":1,"syllabus":2}[x["role"]]))[:limit],"warning":"Keyword search is a discovery aid, not a completeness guarantee."}

def read_section(job_id,topic_index,offset=0,limit=MAX_TEXT):
    d,m=job(job_id)
    require(type(topic_index)==int and 1<=topic_index<=len(m["topics"]),"Invalid topic")
    return bounded_text((d/"sections"/f"{topic_index}.md").read_text(encoding="utf-8"),offset,limit)

def review_section(job_id,topic_index,evidence,checks,issues):
    """Record a separate model review, not an automated factual guarantee."""
    d,m=job(job_id)
    require(type(topic_index)==int and 1<=topic_index<=len(m["topics"]),"Invalid topic")
    f=d/"sections"/f"{topic_index}.md"
    require(f.is_file(),"Draft section first")
    t=f.read_text(encoding="utf-8")
    required={"source_support","syllabus_coverage","equations_examples","figures","exam_depth"}
    require(isinstance(checks,dict) and set(checks)==required and all(type(v)==bool for v in checks.values()),"Review all quality checks")
    require(isinstance(issues,list) and len(issues)<=30 and all(isinstance(x,str) and 0<len(x)<=500 for x in issues),"Invalid review findings")
    require(isinstance(evidence,list) and 0<len(evidence)<=300 and all(isinstance(x,str) and REF.fullmatch(x) for x in evidence),"Supply reviewed source-page references")
    cited={x.group(0) for x in REF.finditer(t)}
    valid={f"[[source:{s['id']}:p{n}]]" for s in m["sources"] if s["role"]!="syllabus" for n in s["pages"]}
    require(cited and cited<=set(evidence)<=valid,"Review every cited page using job sources")
    passed=all(checks.values()) and not issues
    review={"topic_index":topic_index,"revision":m["revision"],"section_sha256":digest(f),"evidence":evidence,"checks":checks,"issues":issues,"passed":passed}
    m.setdefault("reviews",{})[str(topic_index)]=review
    m.pop("packaged_revision",None)
    write_json(d/"manifest.json",m)
    return review


def reviewed_topics(d,m):
    return [i for i in range(1,len(m["topics"])+1)
            if (d/"sections"/f"{i}.md").is_file()
            and (r:=m.get("reviews",{}).get(str(i),{})).get("passed") is True
            and r.get("revision")==m["revision"]
            and r.get("section_sha256")==digest(d/"sections"/f"{i}.md")]

def workflow(job_id):
    d,m=job(job_id)
    done=[i for i in range(1,len(m["topics"])+1) if (d/"sections"/f"{i}.md").is_file()]
    reviewed=reviewed_topics(d,m)
    result={"job_id":job_id,"revision":m["revision"],"drafted":done,"reviewed":reviewed,
            "total_topics":len(m["topics"])}
    for s in m["sources"]:
        if s["scanned"]:
            return result|{"next":"ocr","arguments":{"job_id":job_id,"source_id":s["id"],"page":s["scanned"][0]}}
    for i,t in enumerate(m["topics"],1):
        if i not in done:
            candidates=search(job_id,t,limit=5)["matches"] if any(len(x)>1 for x in re.findall(r"\w+",t)) else []
            return result|{"next":"draft","topic_index":i,"topic":t,"source_candidates":candidates}
    v=validate(job_id,persist=False)
    if not v["structural_pass"]:
        return result|{"next":"revise","issues":v["issues"]}
    for i,t in enumerate(m["topics"],1):
        if i not in reviewed:
            review=m.get("reviews",{}).get(str(i),{})
            if review.get("revision")==m["revision"] and review.get("passed") is False:
                return result|{"next":"revise","topic_index":i,"topic":t,"issues":review["issues"],"failed_checks":[k for k,v in review["checks"].items() if not v]}
            return result|{"next":"semantic_review","topic_index":i,"topic":t}
    if status(job_id)["package_ready"]:
        return result|{"next":"deliver","artifact":str(d/"notes.zip"),"sha256":digest(d/"notes.zip")}
    return result|{"next":"package"}


def advance(job_id):
    """Execute only a deterministic pending step; model work stays with the active agent."""
    step=workflow(job_id)
    if step["next"]=="ocr":
        ocr(**step["arguments"])
    elif step["next"]=="package":
        package(job_id)
    else:
        return step
    return workflow(job_id)

def list_jobs():
    jobs=[]
    for d in sorted((ROOT/"jobs").iterdir(),key=lambda p:p.stat().st_mtime,reverse=True)[:100]:
        if not ID.fullmatch(d.name) or d.is_symlink() or not (d/"manifest.json").is_file():continue
        _,m=job(d.name)
        jobs.append({"job_id":d.name,"title":m["title"],"revision":m["revision"],
                     "total_topics":len(m["topics"]),"reviewed":reviewed_topics(d,m)})
    return {"jobs":jobs}

ACTIONS={"extract_office_figure":extract_office_figure,"advance":advance,"jobs":list_jobs,"workflow":workflow,"review_section":review_section,"resources":list_resources,"probe":inspect_resource,"prepare":prepare,"status":status,"read_page":read_page,"figures":figures,"preview":preview,"figure_preview":figure_preview,"crop":crop,"ocr":ocr,"write_section":write_section,"validate":validate,"package":package,"artifact":artifact,"prompt":get_prompt,"search":search,"read_section":read_section}
if __name__=="__main__":
    os.umask(0o077)
    try:
        require(len(sys.argv)==3 and sys.argv[1] in ACTIONS,"Unknown action")
        require(len(sys.argv[2])<=14000,"Request too large")
        args=json.loads(sys.argv[2]);require(isinstance(args,dict),"Expected object")
        setup()
        # Serializes jobs against concurrent native and external clients.
        with (ROOT/".lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            result=ACTIONS[sys.argv[1]](**args)
        print(json.dumps(result,ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"error":str(exc)[:600]}),file=sys.stderr);sys.exit(1)
