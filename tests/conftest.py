import json
from pathlib import Path

import pypdfium2 as pdfium
import pytest

from eisen.drawgen import draw_multipage_pdf, draw_part_pdf, sample_parts
from eisen.schema import Part

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="session")
def parts():
    return sample_parts()


@pytest.fixture(scope="session")
def drawings(tmp_path_factory, parts):
    """Generated drawings with their true placement and printed texts."""
    d = tmp_path_factory.mktemp("drawings")
    out = {}
    for name, part in parts.items():
        out[name] = (d / f"{name}.pdf", draw_part_pdf(part, d / f"{name}.pdf"))
    out["rotated"] = (d / "rotated.pdf", draw_part_pdf(parts["mounting_plate"], d / "rotated.pdf", rotate_page=90))
    out["half"] = (d / "half.pdf", draw_part_pdf(parts["mounting_plate"], d / "half.pdf", drawing_scale=0.5, ctm_scale=0.24,
                                                 origin=(60.0, 80.0)))
    # like AutoCAD's plotter-style export: 1:8, every coordinate rounded to a 600 dpi grid
    out["plotter"] = (d / "plotter.pdf", draw_part_pdf(parts["mounting_plate"], d / "plotter.pdf", drawing_scale=1 / 8,
                                                       grid_dpi=600))
    metas = draw_multipage_pdf([parts["small_plate"], parts["l_bracket"]], d / "batch.pdf")
    out["batch"] = (d / "batch.pdf", metas)
    # an image of the mounting plate drawing, as a raster input (10 px per mm)
    png = d / "mounting_plate.png"
    doc = pdfium.PdfDocument(str(out["mounting_plate"][0]))
    doc[0].render(scale=10 * 25.4 / 72).to_pil().save(png)
    doc.close()
    out["png"] = (png, {"px_per_mm": 10.0})
    return out


@pytest.fixture()
def mp_reading(drawings):
    """A complete, correct reading of the mounting plate drawing, as Claude would write it."""
    text = (FIXTURES / "mounting_plate.mdf.json").read_text()
    data = json.loads(text)
    data["source"]["file"] = str(drawings["mounting_plate"][0])
    return data


def as_part(data) -> Part:
    return Part.model_validate(data)
