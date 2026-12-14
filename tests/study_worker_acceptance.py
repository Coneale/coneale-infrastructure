"""Study worker integration tests using entirely synthetic owner-free sources."""
import base64
import hashlib
import importlib.util
import io
import json
import tempfile
import shutil
import unittest
import zipfile
from pathlib import Path
import pymupdf as pdf

ROOT=Path(__file__).resolve().parents[1]
SPEC=importlib.util.spec_from_file_location("study_worker",ROOT/"pai_mcp/shared_skills/study-notes/scripts/study.py")
m=importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(m)

class StudyTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="coneale-study-test-")
        self.addCleanup(self.tmp.cleanup)
        m.ROOT=Path(self.tmp.name)
        m.setup()
        self.inbox=m.ROOT/"inbox"
        (self.inbox/"syllabus.txt").write_text("Module 1\nRouting tables\nPacket forwarding")
        (self.inbox/"faculty.md").write_text("A forwarding decision uses the destination address.")
        doc=pdf.open()
        pg=doc.new_page(); pg.insert_text((50,60),"Preface")
        pg=doc.new_page(); pg.insert_text((50,60),"A routing table maps destinations to next hops.")
        pg.draw_rect(pdf.Rect(70,110,180,180),color=(0,0,0),fill=(.9,.9,.9))
        pg.insert_text((80,145),"Next hop")
        pg.insert_text((70,200),"Figure 1: routing table")
        pg=doc.new_page();pg.insert_text((50,60),"Packet forwarding uses the next hop.")
        doc.set_page_labels([{"startpage":0,"prefix":"","style":"r","firstpagenum":1},{"startpage":1,"prefix":"","style":"D","firstpagenum":1}])
        doc.save(self.inbox/"textbook.pdf")
        doc.close()
        self.topics=["Routing tables","Packet forwarding"]
        self.sources=[{"file":"syllabus.txt","role":"syllabus"},{"file":"textbook.pdf","role":"textbook","first":1,"last":2,"numbering":"printed"},{"file":"faculty.md","role":"faculty"}]
    def make_job(self):
        return m.prepare("CN Module 1",self.topics,self.sources)["job_id"]
    def test_full_workflow(self):
        p=m.inspect_resource("textbook.pdf")
        self.assertEqual([x["label"] for x in p["pages"]],["i","1","2"])
        self.sources.append(dict(self.sources[-1]))
        j=self.make_job();d,s=m.job(j)
        self.assertEqual(s["sources"][1]["pages"],[2,3])
        self.assertEqual(s["duplicates"],["faculty.md"])
        with pdf.open(d/"slices/s02.pdf") as sliced:
            self.assertEqual(len(sliced),2)
            self.assertIn("routing table",sliced[0].get_text())
        self.assertIn("routing table",m.read_page(j,"s02",2)["text"])
        self.assertEqual(m.search(j,"forwarding")["matches"][0]["role"],"textbook")
        boxes=m.figures(j,"s02",2)
        self.assertTrue(boxes["candidates"])
        self.assertIn("Figure 1",boxes["captions"][0]["text"])
        self.assertTrue(base64.b64decode(m.preview(j,"s02",2)["base64"]).startswith(b"\xff\xd8"))
        v=m.crop(j,"s02",2,[65,105,185,185],"Figure 1: routing table")
        self.assertTrue((d/v["path"]).read_bytes().startswith(b"\x89PNG"))
        pix=pdf.Pixmap(str(d/v["path"]))
        self.assertGreater(pix.width,200)
        self.assertGreater(len(set(pix.samples)),1)
        self.assertTrue(base64.b64decode(m.figure_preview(j,v["id"])["base64"]).startswith(b"\xff\xd8"))
        self.assertIn("reconstruction",m.get_prompt(j)["prompt"])
        m.write_section(j,1,"# Routing tables\nA routing table maps destinations to next hops. [[source:s02:p2]]\n"+v["markdown"])
        m.write_section(j,2,"# Packet forwarding\nForwarding uses the next hop. [[source:s02:p3]]")
        report=m.validate(j)
        self.assertTrue(report["structural_pass"],report)
        self.assertEqual(m.workflow(j)["next"],"semantic_review")
        with self.assertRaises(ValueError):m.package(j)
        checks={k:True for k in ("source_support","syllabus_coverage","equations_examples","figures","exam_depth")}
        with self.assertRaises(ValueError):m.review_section(j,1,["[[source:s02:p3]]"],checks,[])
        m.review_section(j,1,["[[source:s02:p2]]"],{**checks,"exam_depth":False},["Expand explanation"])
        self.assertEqual(m.workflow(j)["next"],"revise")
        self.assertEqual(m.workflow(j)["topic_index"],1)
        m.review_section(j,1,["[[source:s02:p2]]"],checks,[])
        m.review_section(j,2,["[[source:s02:p3]]"],checks,[])
        self.assertEqual(m.workflow(j)["next"],"package")
        self.assertEqual(m.advance(j)["next"],"deliver")
        packaged=m.package(j)
        self.assertEqual(m.workflow(j)["next"],"deliver")
        self.assertIn(j,[x["job_id"] for x in m.list_jobs()["jobs"]])
        self.assertFalse(packaged["notion_import_verified"])
        blob=b"";offset=0
        while offset is not None:
            result=m.artifact(j,offset,limit=123)
            blob+=base64.b64decode(result["base64"])
            offset=result["next_offset"]
        self.assertEqual(hashlib.sha256(blob).hexdigest(),packaged["sha256"])
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            self.assertEqual(set(z.namelist()),{"Notes.md",v["path"]})
            self.assertIsNone(z.testzip())
            notes=z.read("Notes.md").decode()
            self.assertIn(v["path"],notes)
            self.assertIn("textbook.pdf, PDF/source page 2",notes)
            self.assertLess(notes.index("# Routing tables"),notes.index("# Packet forwarding"))
        m.write_section(j,2,"An additional source-backed sentence. [[source:s03:p1]]",append=True)
        self.assertFalse(m.status(j)["package_ready"])
        self.assertEqual(m.workflow(j)["next"],"semantic_review")
        with self.assertRaises(ValueError):m.package(j)
        with self.assertRaises(ValueError):m.artifact(j)
    def test_bounds_and_gaps(self):
        j=self.make_job()
        with self.assertRaises(ValueError):m.read_page(j,"s02",1)
        with self.assertRaises(ValueError):m.crop(j,"s02",2,[-5,0,30,40],"Invalid")
        with self.assertRaises(ValueError):m.write_section(j,1,"# Wrong\nText")
        m.write_section(j,1,"# Routing tables\nUnknown [[gap]] [[source:s02:p999]]\n![bad](../../file.png)")
        v=m.validate(j)
        self.assertFalse(v["structural_pass"])
        self.assertTrue(any("source gap" in x for x in v["issues"]))
        self.assertTrue(any("Missing topic" in x for x in v["issues"]))
        with self.assertRaises(ValueError):m.package(j)
        with self.assertRaises(ValueError):m.inspect_resource("../outside.pdf")
        (self.inbox/"link.pdf").symlink_to(self.inbox/"textbook.pdf")
        with self.assertRaises(ValueError):m.inspect_resource("link.pdf")
    def test_beeper_adapter_fails_closed(self):
        entry=dict(self.sources[-1],origin={"type":"beeper","group_id":"faculty-group","attachment_id":"att-1"})
        with self.assertRaises(ValueError):m.origin(entry)
        (m.ROOT/"allowed-groups.json").write_text(json.dumps(["faculty-group"]))
        self.assertEqual(m.origin(entry)["attachment_id"],"att-1")
        entry["origin"]["group_id"]="other"
        with self.assertRaises(ValueError):m.origin(entry)
    def test_owner_prompt_override(self):
        j=self.make_job();(m.ROOT/"owner-prompt.md").write_text("Owner supplied original" + " x" * 7800)
        (m.ROOT/"learn-skill.md").write_text("Reviewed learning skill")
        p=m.get_prompt(j)
        self.assertEqual(p["prompt_status"],"owner-supplied")
        self.assertTrue(p["prompt"].startswith("Owner supplied original"))
        self.assertGreater(len(p["prompt"]),12000)
        self.assertIsNone(p["scope_override"])
        (m.ROOT/"owner-prompt.md").write_text("x" * 24001)
        self.assertNotEqual(m.get_prompt(j)["prompt_status"],"owner-supplied")
    @unittest.skipUnless(shutil.which("tesseract"),"Tesseract is optional")
    def test_scanned_pdf_ocr(self):
        doc=pdf.open()
        pg=doc.new_page(width=400,height=200)
        pg.insert_text((25,90),"Packet routing",fontsize=24)
        raster=pg.get_pixmap(matrix=pdf.Matrix(2,2))
        scan=pdf.open(); page=scan.new_page(width=400,height=200)
        page.insert_image(page.rect,pixmap=raster)
        scan.save(self.inbox/"scan.pdf");scan.close();doc.close()
        self.sources.append({"file":"scan.pdf","role":"faculty"})
        j=self.make_job()
        self.assertTrue(m.read_page(j,"s04",1)["needs_ocr"])
        self.assertTrue(m.figures(j,"s04",1)["candidates"])
        result=m.ocr(j,"s04",1)
        self.assertTrue(result["ocr"])
        self.assertIn("routing",m.read_page(j,"s04",1)["text"].lower())
        self.assertFalse(m.read_page(j,"s04",1)["needs_ocr"])

    def test_office_original_images(self):
        doc=pdf.open();page=doc.new_page(width=60,height=40)
        page.insert_text((5,20),"Figure")
        raw=page.get_pixmap().tobytes("png");doc.close()
        ns="http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        for kind,part,target,media in [("pptx","ppt/slides/slide1.xml","../media/image1.png","ppt/media/image1.png"),("docx","word/document.xml","media/image1.png","word/media/image1.png")]:
            p=self.inbox/("faculty."+kind)
            rel=str(Path(part).parent/"_rels"/(Path(part).name+".rels"))
            with zipfile.ZipFile(p,"w") as z:
                z.writestr(part,f'<root xmlns:r="{ns}"><image r:embed="rId1"/></root>')
                z.writestr(rel,f'<Relationships><Relationship Id="rId1" Type="{ns}/image" Target="{target}"/><Relationship Id="bad" Type="{ns}/image" Target="https://example.com/x" TargetMode="External"/></Relationships>')
                z.writestr(media,raw)
            self.sources.append({"file":p.name,"role":"faculty"})
        j=self.make_job()
        for sid in ("s04","s05"):
            candidates=m.figures(j,sid,1)["candidates"]
            self.assertEqual(len(candidates),1)
            result=m.extract_office_figure(j,sid,1,"rId1","Original figure")
            d,_=m.job(j);self.assertEqual((d/result["path"]).read_bytes(),raw)
            self.assertEqual(result["sha256"],hashlib.sha256(raw).hexdigest())
            self.assertTrue(m.figure_preview(j,result["id"])["base64"])
            with self.assertRaises(ValueError):m.extract_office_figure(j,sid,1,"bad","Invalid")

    def test_office_text(self):
        with zipfile.ZipFile(self.inbox/"faculty.pptx","w") as z:
            z.writestr("ppt/slides/slide1.xml",'<p:sld xmlns:p="urn:p" xmlns:a="urn:a"><a:t>Routing slide</a:t></p:sld>')
        self.assertEqual(m.doc_texts(self.inbox/"faculty.pptx"),["Routing slide"])

if __name__=="__main__":unittest.main(verbosity=2)
