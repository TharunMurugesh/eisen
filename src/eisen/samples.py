"""Sample drawings for trying the reader (needs reportlab)."""

from __future__ import annotations

import random
from pathlib import Path

from .drawgen import draw_multipage_pdf, draw_part_pdf, sample_parts
from .schema import Part


def random_part(seed: int) -> Part:
    """A plausible random plate: hole pattern, maybe a slot and a cutout. For blind reading tests."""
    rng = random.Random(seed)
    w = rng.choice(range(80, 205, 5))
    h = rng.choice(range(50, 125, 5))
    m = rng.choice([10, 12, 12.5, 15, 20])
    d = rng.choice([5.5, 6.6, 9.0, 11.0])
    cuts = [{"id": f"H{i}", "type": "circle", "x": x, "y": y, "d": d}
            for i, (x, y) in enumerate([(m, h - m), (w - m, h - m), (m, m), (w - m, m)], start=1)]
    if rng.random() < 0.8:
        sw = rng.choice([6, 8, 10])
        sl = rng.choice([15, 20, 25, 30])
        cuts.append({"id": "S1", "type": "slot", "x": w / 2, "y": h / 2 + rng.choice([0, 5, -5]), "length": sl, "width": sw,
                     "length_type": rng.choice(["center_to_center", "overall"])})
    if rng.random() < 0.6:
        rw, rh = rng.choice([12, 16, 20]), rng.choice([8, 10])
        cuts.append({"id": "R1", "type": "rect", "x": w / 2, "y": m, "width": rw, "height": rh,
                     "corner_radius": rng.choice([0, 1, 2])})
    return Part.model_validate({
        "units": "mm",
        "part": {"id": f"RND-{seed}", "name": "Random Plate", "material": rng.choice(["S235JR", "DC01", "AlMg3", "1.4301"]),
                 "thickness": rng.choice([1.5, 2, 3, 4, 5]), "revision": rng.choice(["A", "B", "C"])},
        "outline": {"type": "rect", "width": w, "height": h, "corner_radius": rng.choice([0, 0, 3, 5])},
        "cutouts": cuts,
    })


def write_samples(out_dir: str | Path) -> list[str]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    parts = sample_parts()
    done = []
    for name, part in parts.items():
        draw_part_pdf(part, out / f"{name}.pdf")
        done.append(str(out / f"{name}.pdf"))
    draw_part_pdf(parts["mounting_plate"], out / "mounting_plate_rotated.pdf", rotate_page=90)
    done.append(str(out / "mounting_plate_rotated.pdf"))
    draw_part_pdf(parts["mounting_plate"], out / "mounting_plate_1to2.pdf", drawing_scale=0.5, ctm_scale=0.24,
                  origin=(60.0, 80.0))
    done.append(str(out / "mounting_plate_1to2.pdf"))
    draw_multipage_pdf([parts["small_plate"], parts["l_bracket"]], out / "batch_two_parts.pdf")
    done.append(str(out / "batch_two_parts.pdf"))
    return done
