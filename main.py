"""Monthly Portion Completion Report.

Teachers log each class they take (day, subject, module, time, topics). The app
arranges those entries into the monthly report automatically: classes of the same
subject + module merge into one block, chapter numbers are filled in, rows are
ordered by date.

FastAPI + SQLAlchemy. Uses DATABASE_URL (Railway Postgres) or local SQLite.
"""
import io
import os
import re
from datetime import date, datetime
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (Date, DateTime, ForeignKey, Integer, String, Text,
                        create_engine, func, inspect, select, text)
from sqlalchemy.orm import (DeclarativeBase, Mapped, Session, mapped_column,
                            relationship, selectinload)

# ---------------------------------------------------------------- database
db_url = os.getenv("DATABASE_URL", "sqlite:///./local.db")
if db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql+psycopg://", 1)
elif db_url.startswith("postgresql://"):
    db_url = db_url.replace("postgresql://", "postgresql+psycopg://", 1)
engine = create_engine(db_url, pool_pre_ping=True)


class Base(DeclarativeBase):
    pass


class Faculty(Base):
    __tablename__ = "faculty"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)


class Entry(Base):
    """One class taught: a subject + module on a day, with the topics covered."""
    __tablename__ = "entries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    faculty_id: Mapped[int] = mapped_column(ForeignKey("faculty.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date, index=True)
    time_slot: Mapped[str] = mapped_column(String(80), default="")
    batch: Mapped[str] = mapped_column(String(80), default="")
    subject: Mapped[str] = mapped_column(String(200))
    module_name: Mapped[str] = mapped_column(String(200))
    material_type: Mapped[str] = mapped_column(String(10), default="")  # link | text | ""
    material_value: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    topics: Mapped[List["Topic"]] = relationship(
        back_populates="entry", cascade="all, delete-orphan", order_by="Topic.position")


class Topic(Base):
    __tablename__ = "topics"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey("entries.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    chapter: Mapped[str] = mapped_column(String(120), default="")
    topic: Mapped[str] = mapped_column(Text)
    entry: Mapped[Entry] = relationship(back_populates="topics")


FACULTY_SEED = ["Mr Saji", "Mr Midhun", "Mr Rojus", "Ms Sanya", "Ms Susha", "Ms Keerthi",
                "Mr Abhinand", "Ms Bhavni K", "Mr Avinash", "Ms Sarada", "Ms Rashmi", "Mr Gokul"]
SLOT = "9:00 – 12:00 (3 hrs)"
SARADA_SEED = [
    ("Hospital Administration", "Introduction and Overview",
     "Basics of Hospital Administration – Study Material.pdf", "2026-12-02",
     [("Chapter 1", "Introduction to Hosp. Admin"), ("Chapter 2", "Types of Hospitals"),
      ("Chapter 3", "Org Struct. of Hospitals"),
      ("Chapter 4", "Roles & Responsibilities of Hospital Admin")]),
    ("Digital Systems in Healthcare", "Introduction and Overview",
     "Digital Systems in Health Care — Student Reference Handbook.pdf", "2026-12-07",
     [("Chapter 1.1", "Introduction - Overview"), ("Chapter 1.2", "Major Digital Systems Used in India"),
      ("Chapter 1.3", "Digital Health Initiatives in India"), ("Chapter 1.4", "Advantages and Risks"),
      ("Chapter 1.5", "Role of Hospital Admins"), ("Chapter 1.6", "Manual vs Digital Hospitals"),
      ("Chapter 1.7", "Quick Revision and Practice")]),
    ("Digital Systems in Healthcare", "Telemedicine and AI in Healthcare",
     "Telemedicine and Artificial Intelligence in Health Care - Student Reference Handbook.pdf",
     "2026-12-10",
     [("Chapter 2.1", "Types of Telemedicine"), ("Chapter 2.2", "Remote Patient Monitoring"),
      ("Chapter 2.3", "Advantages and Disadvantages of Telemedicine"), ("Chapter 2.4", "AI in Healthcare"),
      ("Chapter 2.5", "Role of Hosp. Admin in AI Systems"),
      ("Chapter 2.6", "Difference between Telemedicine and AI"), ("Chapter 2.7", "QA Discussion")]),
]


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def _migrate_v1(s: Session):
    """Move data from the first version (modules/chapters tables) into entries."""
    tables = inspect(engine).get_table_names()
    if "modules" not in tables or "chapters" not in tables:
        return False
    mods = s.execute(text("SELECT id, faculty_id, batch, subject, module_name, material_type, "
                          "material_value FROM modules ORDER BY id")).all()
    if not mods:
        return False
    for m in mods:
        chs = s.execute(text("SELECT chapter, topic, hours, date FROM chapters WHERE module_id=:i "
                             "ORDER BY position"), {"i": m.id}).all()
        by_day = {}
        for c in chs:
            d = c.date if isinstance(c.date, date) else date.fromisoformat(str(c.date)[:10])
            by_day.setdefault((d, c.hours), []).append(c)
        for (d, hours), rows in by_day.items():
            e = Entry(faculty_id=m.faculty_id, day=d, time_slot=hours or "", batch=m.batch or "",
                      subject=m.subject, module_name=m.module_name,
                      material_type=m.material_type or "", material_value=m.material_value or "")
            e.topics = [Topic(position=i, chapter=r.chapter or "", topic=r.topic) for i, r in enumerate(rows)]
            s.add(e)
    return True


def init_db():
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        if s.scalar(select(func.count(Entry.id))) == 0:
            has_fac = s.scalar(select(Faculty.id).limit(1)) is not None
            if not has_fac:
                s.add_all(Faculty(name=n) for n in FACULTY_SEED)
                s.flush()
            if not _migrate_v1(s) and not has_fac:
                sarada = s.scalar(select(Faculty).where(Faculty.name == "Ms Sarada"))
                for subj, mod, mat, d, chs in SARADA_SEED:
                    e = Entry(faculty_id=sarada.id, day=date.fromisoformat(d), time_slot=SLOT,
                              batch="2026-27", subject=subj, module_name=mod,
                              material_type="text", material_value=mat)
                    e.topics = [Topic(position=i, chapter=c, topic=t) for i, (c, t) in enumerate(chs)]
                    s.add(e)
        s.commit()


# ---------------------------------------------------------------- schemas
class FacultyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


def _clean_material(mtype: str, mval: str) -> tuple:
    mval = (mval or "").strip()
    if not mval:
        return "", ""
    if mtype not in ("link", "text"):
        mtype = "link" if mval.lower().startswith(("http://", "https://")) else "text"
    if mtype == "link" and not mval.lower().startswith(("http://", "https://")):
        raise ValueError("The study material link should start with http:// or https://")
    return mtype, mval


class ClassIn(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    module_name: str = Field(min_length=1, max_length=200)
    time_slot: str = ""
    batch: str = ""
    material_type: str = ""
    material_value: str = ""
    topics: List[str] = Field(min_length=1)
    chapters: List[str] = []

    @field_validator("topics")
    @classmethod
    def _topics(cls, v):
        v = [t.strip() for t in v if t and t.strip()]
        if not v:
            raise ValueError("Add at least one topic")
        return v


class DayIn(BaseModel):
    faculty_id: int
    day: date
    classes: List[ClassIn] = Field(min_length=1)


class TopicEdit(BaseModel):
    chapter: str = ""
    topic: str = Field(min_length=1)


class EntryEdit(BaseModel):
    day: date
    time_slot: str = ""
    batch: str = ""
    subject: str = Field(min_length=1)
    module_name: str = Field(min_length=1)
    material_type: str = ""
    material_value: str = ""
    topics: List[TopicEdit] = Field(min_length=1)


# ---------------------------------------------------------------- helpers
def entry_out(e: Entry) -> dict:
    return {"id": e.id, "faculty_id": e.faculty_id, "day": e.day.isoformat(), "time_slot": e.time_slot,
            "batch": e.batch, "subject": e.subject, "module_name": e.module_name,
            "material_type": e.material_type, "material_value": e.material_value,
            "topics": [{"id": t.id, "chapter": t.chapter, "topic": t.topic} for t in e.topics]}


def chapter_labels(s: Session, faculty_id: int) -> dict:
    """Auto chapter label for every topic of a teacher: "Chapter k.j".

    k = the module's order within its subject (by first day taught), j = the topic's
    position within the module in date order, counted across all months. Topics with a
    label typed by the teacher (or carried over from the sheet) keep that label.
    """
    entries = s.scalars(select(Entry).where(Entry.faculty_id == faculty_id)
                        .options(selectinload(Entry.topics)).order_by(Entry.day, Entry.id)).all()
    module_order, counts, last, labels = {}, {}, {}, {}
    for e in entries:
        subj, mod = e.subject.strip().lower(), e.module_name.strip().lower()
        key = (subj, mod)
        mods = module_order.setdefault(subj, [])
        if mod not in mods:
            mods.append(mod)
        k = mods.index(mod) + 1
        for t in e.topics:
            counts[key] = counts.get(key, 0) + 1
            label = t.chapter.strip()
            if not label:
                label = f"Chapter {k}.{counts[key]}"
                prev = last.get(key, "")
                m2 = re.fullmatch(r"(.*?)(\d+)\.(\d+)", prev)
                m1 = re.fullmatch(r"(.*?)(\d+)", prev)
                if m2:    # continue "Chapter 2.7" -> "Chapter 2.8"
                    label = f"{m2.group(1)}{m2.group(2)}.{int(m2.group(3)) + 1}"
                elif m1:  # continue "Chapter 4" -> "Chapter 5"
                    label = f"{m1.group(1)}{int(m1.group(2)) + 1}"
            labels[t.id] = last[key] = label
    return labels


def tidy_slot(slot: str) -> str:
    return re.sub(r"(\d)\s*[-–]\s*(\d)", r"\1 – \2", slot or "")


def month_range(month: str):
    y, m = map(int, month.split("-"))
    start = date(y, m, 1)
    end = date(y + (m == 12), (m % 12) + 1, 1)
    return start, end


def build_report(s: Session, faculty_id: int, month: str) -> dict:
    start, end = month_range(month)
    entries = s.scalars(select(Entry).where(Entry.faculty_id == faculty_id, Entry.day >= start,
                                            Entry.day < end)
                        .options(selectinload(Entry.topics)).order_by(Entry.day, Entry.id)).all()
    labels = chapter_labels(s, faculty_id)
    groups, index = [], {}
    for e in entries:
        key = (e.subject.strip().lower(), e.module_name.strip().lower())
        if key not in index:
            index[key] = len(groups)
            groups.append({"subject": e.subject, "module_name": e.module_name, "batch": e.batch,
                           "material_type": "", "material_value": "", "rows": [], "entry_ids": []})
        g = groups[index[key]]
        g["entry_ids"].append(e.id)
        if e.batch:
            g["batch"] = e.batch
        if e.material_value:
            g["material_type"], g["material_value"] = e.material_type, e.material_value
        for t in e.topics:
            g["rows"].append({"chapter": labels.get(t.id, t.chapter), "topic": t.topic, "hours": tidy_slot(e.time_slot),
                              "date": e.day.isoformat(), "entry_id": e.id,
                              "topic_id": t.id, "own_chapter": t.chapter, "time_slot": e.time_slot})
    fac = s.get(Faculty, faculty_id)
    return {"faculty": fac.name if fac else "", "month": month, "groups": groups,
            "total_classes": len(entries), "total_topics": sum(len(g["rows"]) for g in groups)}


# ---------------------------------------------------------------- app
app = FastAPI(title="Monthly Portion Completion Report")
STATIC = Path(__file__).parent / "static"


@app.on_event("startup")
def _startup():
    init_db()


@app.get("/")
@app.get("/report")
@app.get("/t/{slug}")
def index(slug: Optional[str] = None):
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/api/faculty")
def list_faculty():
    with Session(engine) as s:
        return [{"id": f.id, "name": f.name, "slug": slugify(f.name)}
                for f in s.scalars(select(Faculty).order_by(Faculty.name))]


@app.post("/api/faculty", status_code=201)
def add_faculty(body: FacultyIn):
    name = " ".join(body.name.split())
    with Session(engine) as s:
        f = s.scalar(select(Faculty).where(func.lower(Faculty.name) == name.lower()))
        if not f:
            f = Faculty(name=name)
            s.add(f)
            s.commit()
        return {"id": f.id, "name": f.name, "slug": slugify(f.name)}


@app.get("/api/faculty/{faculty_id}/suggestions")
def suggestions(faculty_id: int):
    """What this teacher entered before, newest first: used to pre-fill and offer buttons."""
    with Session(engine) as s:
        entries = s.scalars(select(Entry).where(Entry.faculty_id == faculty_id)
                            .order_by(Entry.day.desc(), Entry.id.desc()).limit(300)).all()
        subjects, slots = {}, []
        for e in entries:
            sub = subjects.setdefault(e.subject, {"subject": e.subject, "modules": [], "batch": e.batch,
                                                  "time_slot": e.time_slot, "material": {}})
            if e.module_name not in sub["modules"]:
                sub["modules"].append(e.module_name)
            if e.material_value and e.module_name not in sub["material"]:
                sub["material"][e.module_name] = {"type": e.material_type, "value": e.material_value}
            slot = tidy_slot(e.time_slot)
            if slot and slot not in slots:
                slots.append(slot)
            sub["time_slot"] = tidy_slot(sub["time_slot"])
        return {"subjects": list(subjects.values()), "time_slots": slots[:4],
                "batch": entries[0].batch if entries else ""}


@app.post("/api/days", status_code=201)
def save_day(body: DayIn):
    """Save everything taught on one day: one entry per subject/class."""
    with Session(engine) as s:
        if not s.get(Faculty, body.faculty_id):
            raise HTTPException(404, "Teacher not found")
        created = []
        for c in body.classes:
            try:
                mtype, mval = _clean_material(c.material_type, c.material_value)
            except ValueError as err:
                raise HTTPException(422, str(err))
            e = Entry(faculty_id=body.faculty_id, day=body.day, time_slot=c.time_slot.strip(),
                      batch=c.batch.strip(), subject=c.subject.strip(), module_name=c.module_name.strip(),
                      material_type=mtype, material_value=mval)
            e.topics = [Topic(position=i, chapter=(c.chapters[i].strip() if i < len(c.chapters) else ""), topic=t)
                        for i, t in enumerate(c.topics)]
            s.add(e)
            s.flush()
            created.append(e)
        s.commit()
        return [entry_out(e) for e in created]


@app.get("/api/entries")
def list_entries(faculty_id: int, month: str = Query(..., pattern=r"^\d{4}-\d{2}$")):
    start, end = month_range(month)
    with Session(engine) as s:
        q = (select(Entry).where(Entry.faculty_id == faculty_id, Entry.day >= start, Entry.day < end)
             .options(selectinload(Entry.topics)).order_by(Entry.day.desc(), Entry.id.desc()))
        return [entry_out(e) for e in s.scalars(q)]


@app.put("/api/entries/{entry_id}")
def edit_entry(entry_id: int, body: EntryEdit):
    with Session(engine) as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise HTTPException(404, "Entry not found")
        try:
            mtype, mval = _clean_material(body.material_type, body.material_value)
        except ValueError as err:
            raise HTTPException(422, str(err))
        e.day, e.time_slot, e.batch = body.day, body.time_slot.strip(), body.batch.strip()
        e.subject, e.module_name = body.subject.strip(), body.module_name.strip()
        e.material_type, e.material_value = mtype, mval
        e.topics = [Topic(position=i, chapter=t.chapter.strip(), topic=t.topic.strip())
                    for i, t in enumerate(body.topics)]
        s.commit()
        s.refresh(e)
        return entry_out(e)


@app.delete("/api/entries/{entry_id}", status_code=204)
def delete_entry(entry_id: int):
    with Session(engine) as s:
        e = s.get(Entry, entry_id)
        if not e:
            raise HTTPException(404, "Entry not found")
        s.delete(e)
        s.commit()


# ---------------------------------------------------------------- fine-grained edits (report page)
class TopicPatch(BaseModel):
    topic: Optional[str] = None
    chapter: Optional[str] = None
    day: Optional[date] = None        # these two belong to the class the topic came from
    time_slot: Optional[str] = None


@app.patch("/api/topics/{topic_id}")
def patch_topic(topic_id: int, body: TopicPatch):
    """Fix one line of the report. A changed day/time moves just this topic if its class has others."""
    with Session(engine) as s:
        t = s.get(Topic, topic_id)
        if not t:
            raise HTTPException(404, "Topic not found")
        if body.topic is not None:
            if not body.topic.strip():
                raise HTTPException(422, "The topic can't be empty")
            t.topic = body.topic.strip()
        if body.chapter is not None:
            t.chapter = body.chapter.strip()
        e = t.entry
        new_day = body.day if body.day is not None else e.day
        new_slot = body.time_slot.strip() if body.time_slot is not None else e.time_slot
        if (new_day, new_slot) != (e.day, e.time_slot):
            if len(e.topics) == 1:
                e.day, e.time_slot = new_day, new_slot
            else:  # split this topic into its own class on the new day/time
                n = Entry(faculty_id=e.faculty_id, day=new_day, time_slot=new_slot, batch=e.batch,
                          subject=e.subject, module_name=e.module_name,
                          material_type=e.material_type, material_value=e.material_value)
                e.topics.remove(t)
                n.topics = [Topic(position=0, chapter=t.chapter, topic=t.topic)]
                s.add(n)
        s.commit()
        return {"ok": True}


@app.delete("/api/topics/{topic_id}")
def delete_topic(topic_id: int):
    """Remove one line. Returns the class as it was, so the page can offer Undo."""
    with Session(engine) as s:
        t = s.get(Topic, topic_id)
        if not t:
            raise HTTPException(404, "Topic not found")
        e = t.entry
        before = entry_out(e)
        if len(e.topics) == 1:
            s.delete(e)
        else:
            e.topics.remove(t)
            for i, x in enumerate(e.topics):
                x.position = i
        s.commit()
        return {"before": before}


class GroupEdit(BaseModel):
    entry_ids: List[int] = Field(min_length=1)
    subject: str = Field(min_length=1, max_length=200)
    module_name: str = Field(min_length=1, max_length=200)
    batch: str = ""
    material_type: str = ""
    material_value: str = ""


@app.put("/api/groups")
def edit_group(body: GroupEdit):
    """Rename / fix a whole module block of the report (all its classes at once)."""
    try:
        mtype, mval = _clean_material(body.material_type, body.material_value)
    except ValueError as err:
        raise HTTPException(422, str(err))
    with Session(engine) as s:
        entries = s.scalars(select(Entry).where(Entry.id.in_(body.entry_ids))).all()
        for e in entries:
            e.subject, e.module_name, e.batch = body.subject.strip(), body.module_name.strip(), body.batch.strip()
            e.material_type, e.material_value = mtype, mval
        s.commit()
        return {"updated": len(entries)}


class IdsIn(BaseModel):
    entry_ids: List[int] = Field(min_length=1)


@app.post("/api/groups/delete")
def delete_group(body: IdsIn):
    """Remove a whole module block. Returns what was removed, for Undo."""
    with Session(engine) as s:
        entries = s.scalars(select(Entry).where(Entry.id.in_(body.entry_ids))
                            .options(selectinload(Entry.topics))).all()
        out = [entry_out(e) for e in entries]
        for e in entries:
            s.delete(e)
        s.commit()
        return {"removed": out}


class RestoreIn(BaseModel):
    entries: List[dict]


@app.post("/api/entries/restore")
def restore_entries(body: RestoreIn):
    """Undo: put back classes exactly as they were (ids change, content and chapters don't)."""
    with Session(engine) as s:
        for d in body.entries:
            e = s.get(Entry, d["id"])
            if e:  # class still exists (a single line was removed): put the lines back
                e.topics = [Topic(position=i, chapter=t.get("chapter", ""), topic=t["topic"])
                            for i, t in enumerate(d["topics"])]
                continue
            e = Entry(faculty_id=d["faculty_id"], day=date.fromisoformat(d["day"]), time_slot=d.get("time_slot", ""),
                      batch=d.get("batch", ""), subject=d["subject"], module_name=d["module_name"],
                      material_type=d.get("material_type", ""), material_value=d.get("material_value", ""))
            e.topics = [Topic(position=i, chapter=t.get("chapter", ""), topic=t["topic"])
                        for i, t in enumerate(d["topics"])]
            s.add(e)
        s.commit()
        return {"ok": True}


@app.get("/api/report")
def report(faculty_id: int, month: str = Query(..., pattern=r"^\d{4}-\d{2}$")):
    with Session(engine) as s:
        return build_report(s, faculty_id, month)


@app.get("/api/report.xlsx")
def report_xlsx(faculty_id: int, month: str = Query(..., pattern=r"^\d{4}-\d{2}$")):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    with Session(engine) as s:
        r = build_report(s, faculty_id, month)
    y, m = map(int, month.split("-"))
    mname = date(y, m, 1).strftime("%B %Y").upper()
    wb = Workbook()
    ws = wb.active
    ws.title = (r["faculty"] or "Report")[:31]
    thin = Side(style="thin", color="999999")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    center = Alignment(horizontal="center", vertical="center", wrap_text=True)
    left = Alignment(horizontal="left", vertical="center", wrap_text=True)
    head_fill = PatternFill("solid", fgColor="F4EBE0")
    cols = ["S.NO", "BATCH", "SUBJECT", "MODULE NAME", "MODULE", "TOPIC", "HOURS", "DATE",
            "STUDY MATERIAL USED FOR MODULE (LINK)"]
    widths = [7, 11, 24, 26, 13, 40, 22, 13, 44]
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[chr(64 + i)].width = w
    ws.merge_cells("A1:I2")
    ws["A1"] = f"MONTHLY PORTION COMPLETION REPORT - {mname}"
    ws["A1"].font, ws["A1"].alignment, ws["A1"].fill = Font(bold=True, size=14), center, head_fill
    ws.merge_cells("A3:I3")
    ws["A3"] = f"FACULTY NAME :- {r['faculty'].upper()}"
    ws["A3"].font, ws["A3"].alignment = Font(bold=True), left
    for i, c in enumerate(cols, 1):
        cell = ws.cell(row=4, column=i, value=c)
        cell.font, cell.alignment, cell.fill, cell.border = Font(bold=True), center, head_fill, box
    row = 5
    for n, g in enumerate(r["groups"], 1):
        k = len(g["rows"])
        for j, t in enumerate(g["rows"]):
            d = date.fromisoformat(t["date"]).strftime("%d-%m-%Y")
            vals = [n, g["batch"], g["subject"], g["module_name"], t["chapter"], t["topic"], t["hours"], d,
                    g["material_value"]]
            for i, v in enumerate(vals, 1):
                cell = ws.cell(row=row + j, column=i, value=v if (j == 0 or i in (5, 6, 7, 8)) else None)
                cell.alignment, cell.border = (left if i in (3, 4, 6, 9) else center), box
            if g["material_type"] == "link" and j == 0:
                ws.cell(row=row, column=9).hyperlink = g["material_value"]
                ws.cell(row=row, column=9).font = Font(color="1155CC", underline="single")
        if k > 1:
            for col in "ABCDI":
                ws.merge_cells(f"{col}{row}:{col}{row + k - 1}")
        row += k
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    fname = f"Portion report - {r['faculty']} - {mname.title()}.xlsx"
    return StreamingResponse(buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{fname}"'})
