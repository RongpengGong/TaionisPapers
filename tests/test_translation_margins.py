"""Repeated numeric measurements must never be treated like repeated page numbers."""
import pymupdf
import pytest

from papermap import translate as tr
from papermap.translation_coverage import coverage_gaps


@pytest.mark.parametrize("scan", [False, True])
def test_keep_measurements_and_caption_but_drop_page_furniture(tmp_path, monkeypatch, scan):
    path = tmp_path / "repeated.pdf"
    pages = []
    with pymupdf.open() as pdf:
        for i in range(1, 7):
            page = pdf.new_page(width=600, height=800)
            lines = [
                (26, f"Annual example journal of book design, volume 16, page {i}"),
                (61, f"Figure {i}. Comparison of the two editions in the trial."),
                (190, f"The number of books retained for the first collection was {20 + i}."),
                (235, "Every participant read the same paragraph twice."),
                (430, "Annual example journal of book design, volume 16, page 6"),
                (774, f"Fictional publisher. This is the bottom of sample page {i}."),
            ]
            for y, text in lines:
                page.insert_text((55, y), text, fontsize=11)
            pages.append(lines)
        pdf.save(path)
    if scan:
        def words(page, *args, **kwargs):
            result = []
            for n, (y, line) in enumerate(pages[page.number]):
                for i, word in enumerate(line.split()):
                    result.append([40 + 22*i, y-11, 61 + 22*i, y+1, word, n])
            return result
        monkeypatch.setattr(tr.ocr, "page_words", words)
    rows = tr.paragraphs(path, cache=tmp_path if scan else None, automatic_ocr=False)
    for i, lines in enumerate(pages):
        text = " ".join(p["src"] for p in rows if p["page"] == i)
        for _, body in lines[1:-1]:
            assert body in text
        assert text.count("Annual example journal") == 1
        assert "Fictional publisher" not in text


def test_repeated_body_blocks_near_the_page_boundary_retain_every_word(tmp_path):
    path = tmp_path / "numbered.pdf"
    with pymupdf.open() as pdf:
        for i in range(8):
            page = pdf.new_page()
            for j in range(7):
                sequence = i * 7 + j + 1
                top = 29 + j * 108
                text = (f"Sample note {sequence}. We compared the order of the chapters in each copy of the book. "
                        f"The shelf marked {sequence+1} kept the illustration next to the correct paragraph on page {i+1}. "
                        "In this edition the text was printed on a larger sheet and the margins were wider. "
                        "This is a fictional example prepared only for testing local reading and display.")
                assert page.insert_textbox((58, top, 540, top+104), text, fontsize=11) >= 0
        pdf.save(path)
    paras = tr.paragraphs(path)
    assert len(paras) == 56
    assert all(p["src"].startswith(f"Sample note {n}.") and p["src"].endswith("display.")
               for n, p in enumerate(paras, 1))
    assert coverage_gaps(path, paras) == []
