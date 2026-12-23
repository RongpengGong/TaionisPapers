"""Small, synthetic OOXML fragments for the offline viewer and change history."""
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from papermap import remote_web
from papermap.web.app import create_app
from papermap.workbench import office, snapshot, store

from .test_pipeline import make_pipeline
from .test_web import _token


def pack(parts):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in parts.items():
            z.writestr(name, value)
    return buf.getvalue()


def word(revised=True):
    phrase = ('<w:del><w:r><w:delText>一致</w:delText></w:r></w:del>'
              '<w:ins><w:r><w:t>接近</w:t></w:r></w:ins>') if revised else '<w:r><w:t>一致</w:t></w:r>'
    return pack({"word/document.xml": f"""<w:document xmlns:w="urn:word"><w:body>
    <w:p><w:r><w:t>研究记录 · 复核草稿</w:t></w:r></w:p>
    <w:p><w:r><w:t>两次独立测量的结果</w:t></w:r>{phrase}<w:r><w:t>。请对照附表核查每组样本量。</w:t></w:r></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>样本入组记录</w:t><w:tab/><w:t>见附表 1</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
    </w:body></w:document>"""})


def sheet(value=3, formula="B2+1"):
    return pack({"xl/workbook.xml": """<workbook xmlns:r="urn:relationships"><sheets>
        <sheet name="Counts" r:id="r1"/><sheet name="Summary" r:id="r2"/>
        <sheet name="External" r:id="r3"/></sheets></workbook>""",
        "xl/_rels/workbook.xml.rels": """<Relationships><Relationship Id="r1" Target="worksheets/s2.xml"/>
        <Relationship Id="r2" Target="/xl/worksheets/s1.xml"/>
        <Relationship Id="r3" TargetMode="External" Target="https://invalid.invalid/data"/></Relationships>""",
        "xl/sharedStrings.xml": "<sst><si><r><t>Group </t></r><r><t>A</t></r></si></sst>",
        "xl/worksheets/s2.xml": f"""<worksheet><sheetData>
        <row><c r="A1" t="inlineStr"><is><t>Group</t></is></c><c r="B1" t="str"><v>Count</v></c>
        <c r="AA1" t="str"><v>Adjusted</v></c></row>
        <row><c r="A2" t="s"><v>0</v></c><c r="B2"><v>{value}</v></c><c r="AA2"><f>{formula}</f><v>4</v></c></row>
        </sheetData></worksheet>""",
        "xl/worksheets/s1.xml": """<worksheet><sheetData>
        <row><c r="A4" t="b"><v>1</v></c><c r="B4" t="str"><v>&lt;img onerror=alert()&gt;</v></c></row>
        </sheetData></worksheet>"""})


def test_word_preview_and_change():
    a, b = [office.preview(word(flag), ".DOCX") for flag in (False, True)]
    assert b["edits"] == 2 and b["paragraphs"][1][1:3] == [["del", "一致"], ["ins", "接近"]]
    assert b["paragraphs"][2][0][1].endswith("\t见附表 1")
    diff = office.compare(a, b)
    assert diff["total"] == 1 and diff["changes"][0]["at"] == "¶ 2"
    assert "一致" in diff["changes"][0]["old"] and "一致" not in diff["changes"][0]["new"]
    assert office.compare(None, b)["total"] == office.compare(a, None)["total"] == 3


def test_sheets_and_diffs():
    doc = office.preview(sheet(), ".xlsx")
    assert doc["skipped"] == 1
    assert doc["sheets"][0]["columns"] == ["A", "B", "AA"]
    assert doc["sheets"][0]["cells"][3] == ["A", 2, "Group A", ""]
    assert doc["sheets"][1]["cells"][0][2] == "TRUE"
    assert doc["sheets"][1]["cells"][1][2] == "<img onerror=alert()>"
    diff = office.compare(doc, office.preview(sheet(4, "B2+0"), ".xlsx"))
    assert [c["at"] for c in diff["changes"]] == ["Counts · B2", "Counts · AA2"]
    assert diff["changes"][1]["old"] == "=B2+1\n4"
    with pytest.raises(office.OfficeError):
        office.compare(doc, office.preview(word(), ".docx"))


@pytest.mark.parametrize("data", [
    b"broken", pack({"../a.xml": "", "word/document.xml": "<d><body/></d>"}),
    pack({"word/document.xml": "<d><body/></d>", "word/vbaProject.bin": "bad"}),
    pack({"word/document.xml": b'<!DOCTYPE d [<!ENTITY x "x">]><d><body>&x;</body></d>'}),
    pack({"word/document.xml": '<!DOCTYPE d><d><body/></d>'.encode("utf-16")}),
    pack({"word/document.xml": "<d>" * 100 + "<body/>" + "</d>" * 100}),
    pack({"word/document.xml": "<d><body><p><t>" + "z" * 800001 + "</t></p></body></d>"}),
])
def test_rejects_bad_containers_and_xml(data):
    with pytest.raises(office.OfficeError):
        office.preview(data, ".docx")


def test_viewer_safety_and_snapshots(config, registry, tmp_path):
    pipe, _ = make_pipeline(config, registry)
    app = create_app(config, registry, pipe)
    root = tmp_path / "source"
    root.mkdir()
    f = root / "draft.docx"
    f.write_bytes(word(False))
    (tmp_path / "private.docx").write_bytes(word())
    (root / "link.docx").symlink_to(tmp_path / "private.docx")
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        tok = _token(client)
        url = "/api/workbench/office"
        assert remote_web.denied(url)
        files = {"current": ("new.docx", word()), "before": ("old.docx", word(False))}
        assert client.post(url, files=files).status_code == 403
        ok = client.post(url, files=files, headers={"X-PaperMap-CSRF": tok}).json()
        assert ok["ok"] and ok["diff"]["total"] == 1
        assert not client.post(url, files={"current": ("broken.xlsx", b"xx")},
                               headers={"X-PaperMap-CSRF": tok}).json()["ok"]
        pid = store.create_project(registry, "test", [str(root)], auto_approve=False)
        url = f"/api/workbench/projects/{pid}/office"
        assert client.get(url, params={"folder": 0, "rel": f.name}).json()["document"]["edits"] == 0
        for rel in ("../private.docx", "link.docx", str(f), ".hidden.docx"):
            assert client.get(url, params={"folder": 0, "rel": rel}).status_code == 404
        sid = store.create_session(registry, pid, "custom")
        tid = store.start_turn(registry, sid, "test")
        snap = tmp_path / "prev"
        snapshot.take([str(root)], snap)
        store.set_turn(registry, tid, snapshot=str(snap))
        f.write_bytes(word())
        result = client.get(f"/api/workbench/turns/{tid}/diff?folder=0&rel=draft.docx").json()
        assert result["kind"] == "office" and result["diff"]["total"] == 1
        assert f.read_bytes() == word()
