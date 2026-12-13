"""The MDF part description: what to cut, and where every number came from.

Frame: the origin is the lower-left corner of the outline's bounding box, x to the right,
y up (the DXF convention). All lengths are in `units`. Angles are degrees, counter-clockwise.
"""

from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

Point = tuple[float, float]


class _Model(BaseModel):
    # Unknown keys are errors, so a misspelt field ("diameter" for "d") can't be silently dropped.
    model_config = ConfigDict(extra="forbid")


class Evidence(_Model):
    """Where one value came from."""

    source: Literal["printed", "derived", "assumed", "scaled"] = Field(
        description="printed: read from the drawing. derived: arithmetic on printed numbers. "
        "assumed: not on the drawing, inferred (e.g. symmetry); always reviewed. "
        "scaled: measured from drawn geometry; needs a person's approval."
    )
    text_id: str | None = Field(None, description="Id of the printed text from get_text, e.g. 'p1:T12'. Preferred for printed values.")
    text: str | None = Field(None, description="The printed text as read, e.g. '4×Ø6.6'. Required when there is no text_id.")
    calc: str | None = Field(None, description="Arithmetic for derived (or assumed) values using printed numbers, e.g. '70 - 15'.")
    rule: str | None = Field(None, description="Why an assumed value was assumed, e.g. 'mirror of H1 about the vertical centre line'.")
    note: str | None = None


EvidenceMap = dict[str, Evidence]


class LineSeg(_Model):
    type: Literal["line"]
    to: Point


class ArcSeg(_Model):
    type: Literal["arc"]
    to: Point
    center: Point
    direction: Literal["ccw", "cw"] = "ccw"


Segment = Annotated[Union[LineSeg, ArcSeg], Field(discriminator="type")]


class CircleCut(_Model):
    """A round hole."""

    id: str
    type: Literal["circle"]
    x: float = Field(description="Centre x")
    y: float = Field(description="Centre y")
    d: float = Field(gt=0, description="Diameter")
    evidence: EvidenceMap = Field(default_factory=dict, description="Keys: x, y, d")


class SlotCut(_Model):
    """A straight slot with round ends."""

    id: str
    type: Literal["slot"]
    x: float = Field(description="Centre x")
    y: float = Field(description="Centre y")
    length: float = Field(gt=0)
    width: float = Field(gt=0, description="Also the diameter of the round ends")
    length_type: Literal["center_to_center", "overall"] = Field(
        description="What `length` measures: the distance between the end-arc centres, or tip to tip."
    )
    angle: float = Field(0.0, description="Degrees counter-clockwise from the x axis")
    evidence: EvidenceMap = Field(default_factory=dict, description="Keys: x, y, length, width (angle if not 0)")


class RectCut(_Model):
    """A rectangular cutout, optionally with rounded corners."""

    id: str
    type: Literal["rect"]
    x: float = Field(description="Centre x")
    y: float = Field(description="Centre y")
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    corner_radius: float = Field(0.0, ge=0)
    angle: float = 0.0
    evidence: EvidenceMap = Field(default_factory=dict, description="Keys: x, y, width, height (corner_radius, angle if not 0)")


class ProfileCut(_Model):
    """Any closed cutout made of lines and arcs. The last segment must end at `start`."""

    id: str
    type: Literal["profile"]
    start: Point
    segments: list[Segment] = Field(min_length=1)
    evidence: EvidenceMap = Field(default_factory=dict, description="Key: geometry")


class PatternCircle(CircleCut):
    id: str | None = Field(None, description="Not needed: the copies are named after the pattern")


class PatternSlot(SlotCut):
    id: str | None = Field(None, description="Not needed: the copies are named after the pattern")


class PatternRect(RectCut):
    id: str | None = Field(None, description="Not needed: the copies are named after the pattern")


PatternFeature = Annotated[Union[PatternCircle, PatternSlot, PatternRect], Field(discriminator="type")]


class PatternCut(_Model):
    """Equal copies of one circle, slot or rect cutout at a constant pitch: a row (count, dx, dy) or a grid (also count2,
    dx2, dy2). The feature's x, y place the first copy, with its evidence; copy i is i × (dx, dy) from it, and in a grid
    copy (i, j) is also j × (dx2, dy2) from it. The copies are named id.1, id.2, ... (id.1.1, id.1.2, ... in a grid).
    A row of 7 holes at 85 mm pitch: count 7, dx 85, with count evidence such as derived "6 + 1" from "6x85=510"."""

    id: str
    type: Literal["pattern"]
    feature: PatternFeature
    count: int = Field(ge=2, description="Copies along (dx, dy), the first included")
    dx: float = 0.0
    dy: float = 0.0
    count2: int = Field(1, ge=1, description="Rows of copies along (dx2, dy2), for a grid")
    dx2: float = 0.0
    dy2: float = 0.0
    evidence: EvidenceMap = Field(default_factory=dict, description="Keys: count, and dx, dy where not 0; count2, dx2, dy2 in a grid. "
                                  "The feature's own values carry their evidence in feature.evidence.")

    @model_validator(mode="after")
    def _pitch(self):
        if self.dx == 0 and self.dy == 0:
            raise ValueError(f"pattern {self.id}: dx and dy are both 0, so every copy is in the same place")
        if self.count2 > 1 and self.dx2 == 0 and self.dy2 == 0:
            raise ValueError(f"pattern {self.id}: count2 > 1 needs dx2 or dy2")
        return self

    def copies(self) -> list:
        """The copies, as plain cutouts with their own ids and positions."""
        out = []
        for j in range(self.count2):
            for i in range(self.count):
                name = f"{self.id}.{i + 1}" if self.count2 == 1 else f"{self.id}.{j + 1}.{i + 1}"
                out.append(self.feature.model_copy(update={
                    "id": name, "x": self.feature.x + i * self.dx + j * self.dx2, "y": self.feature.y + i * self.dy + j * self.dy2}))
        return out


Cutout = Annotated[Union[CircleCut, SlotCut, RectCut, ProfileCut, PatternCut], Field(discriminator="type")]


class RectOutline(_Model):
    """A rectangular blank. Its lower-left corner is the origin (0, 0)."""

    type: Literal["rect"]
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    corner_radius: float = Field(0.0, ge=0)
    evidence: EvidenceMap = Field(default_factory=dict, description="Keys: width, height (corner_radius if not 0)")


class ProfileOutline(_Model):
    """Any closed outline of lines and arcs; its bounding box's lower-left corner should be (0, 0)."""

    type: Literal["profile"]
    start: Point
    segments: list[Segment] = Field(min_length=1)
    evidence: EvidenceMap = Field(default_factory=dict, description="Key: geometry")


Outline = Annotated[Union[RectOutline, ProfileOutline], Field(discriminator="type")]


class PartInfo(_Model):
    id: str | None = Field(None, description="Drawing or part number, used in the DXF file name")
    name: str | None = None
    revision: str | None = None
    material: str | None = Field(None, description="As printed, e.g. 'S235JR'. Never a default.")
    thickness: float | None = Field(None, gt=0, description="Sheet thickness in `units`. Never a default.")
    quantity: int | None = Field(None, ge=1, description="Usually from the order, not the drawing")
    general_tolerance: str | None = None
    declared_mass_kg: float | None = Field(None, gt=0, description="Mass printed on the drawing; used as a check")
    evidence: EvidenceMap = Field(default_factory=dict, description="Keys: units, material, thickness, quantity, declared_mass_kg")


class View(_Model):
    """Where the part sits on the drawing sheet, so the reading can be checked against what is drawn."""

    origin: Point = Field(description="Sheet coordinates of the part's (0, 0): mm for PDFs, pixels for images, origin at the sheet's lower-left, y up")
    scale: float = Field(gt=0, description="Sheet units per part unit. PDF in mm at 1:1 = 1, at 1:2 = 0.5; inch part at 1:1 = 25.4; images: pixels per part unit")
    rotation: float = Field(0.0, description="Degrees counter-clockwise the part is rotated on the sheet")


class Source(_Model):
    file: str | None = Field(None, description="Path of the drawing this part was read from")
    page: int = Field(1, ge=1)
    view: View | None = None


class Part(_Model):
    format: Literal["MDF"] = "MDF"
    version: str = "0.1"
    units: Literal["mm", "in"]
    part: PartInfo = Field(default_factory=PartInfo)
    outline: Outline
    cutouts: list[Cutout] = Field(default_factory=list)
    source: Source | None = None
    notes: list[str] = Field(default_factory=list)


def expand_cutouts(part: Part) -> list:
    """Every cutout as cut: patterns replaced by their copies."""
    out = []
    for c in part.cutouts:
        out += c.copies() if isinstance(c, PatternCut) else [c]
    return out


def evidence_features(part: Part) -> list[tuple[str, object]]:
    """(owner, feature) for every set of values that carries evidence. A pattern gives two: its feature (the first
    copy's values) and the pattern itself (count and pitch), both under the pattern's id."""
    out: list[tuple[str, object]] = [("outline", part.outline)]
    for c in part.cutouts:
        if isinstance(c, PatternCut):
            out += [(c.id, c.feature), (c.id, c)]
        else:
            out.append((c.id, c))
    return out


# Which parameters of each feature need evidence, and what kind of printed number they are.
FIELD_KIND = {
    "x": "linear", "y": "linear", "width": "linear", "height": "linear", "length": "linear",
    "dx": "linear", "dy": "linear", "dx2": "linear", "dy2": "linear", "count": "count", "count2": "count",
    "d": "diameter", "corner_radius": "radius", "angle": "angle",
    "thickness": "thickness", "quantity": "count", "declared_mass_kg": "mass",
}


def required_params(feature) -> list[str]:
    """Parameters that must carry evidence. Defaults (angle 0, sharp corners) need none."""
    t = feature.type
    if t == "profile":
        return ["geometry"]
    if t == "pattern":
        keys = ["count"] + [k for k in ("dx", "dy") if getattr(feature, k)]
        if feature.count2 > 1:
            keys += ["count2"] + [k for k in ("dx2", "dy2") if getattr(feature, k)]
        return keys
    if isinstance(feature, RectOutline):
        keys = ["width", "height"]
    elif t == "circle":
        keys = ["x", "y", "d"]
    elif t == "slot":
        keys = ["x", "y", "length", "width"]
    else:  # rect cutout
        keys = ["x", "y", "width", "height"]
    if getattr(feature, "corner_radius", 0):
        keys.append("corner_radius")
    if getattr(feature, "angle", 0):
        keys.append("angle")
    return keys
