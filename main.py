"""Monthly Portion Completion Report - simple CRUD app.

FastAPI + SQLAlchemy. Uses DATABASE_URL (Railway Postgres) or falls back to local SQLite.
"""
import os
from datetime import date
from pathlib import Path
from typing import List, Optional

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import (Date, ForeignKey, Integer, String, Text, create_engine,
                        select, UniqueConstraint)
from sqlalchemy.orm import (DeclarativeBase, Mapped, Session, mapped_column,
                            relationship, selectinload)

# ---------- database ----------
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


class Module(Base):
    __tablename__ = "modules"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    faculty_id: Mapped[int] = mapped_column(ForeignKey("faculty.id", ondelete="CASCADE"), index=True)
    month: Mapped[str] = mapped_column(String(7), index=True)  # YYYY-MM
    batch: Mapped[str] = mapped_column(String(80), default="")
    subject: Mapped[str] = mapped_column(String(200))
    module_name: Mapped[str] = mapped_column(String(200))
    material_type: Mapped[str] = mapped_column(String(10), default="text")  # link | text
    material_value: Mapped[str] = mapped_column(Text, default="")
    chapters: Mapped[List["Chapter"]] = relationship(
        back_populates="module", cascade="all, delete-orphan", order_by="Chapter.position")


class Chapter(Base):
    __tablename__ = "chapters"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    module_id: Mapped[int] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    chapter: Mapped[str] = mapped_column(String(120), default="")
    topic: Mapped[str] = mapped_column(Text, default="")
    hours: Mapped[str] = mapped_column(String(80), default="")
    date: Mapped[date] = mapped_column(Date)
    module: Mapped[Module] = relationship(back_populates="chapters")


FACULTY_SEED = ["Mr Saji", "Mr Midhun", "Mr Rojus", "Ms Sanya", "Ms Susha", "Ms Keerthi",
                "Mr Abhinand", "Ms Bhavni K", "Mr Avinash", "Ms Sarada", "Ms Rashmi", "Mr Gokul"]

H = "9:00-12:00 (3 hrs)"
SARADA_SEED = [
    ("2026-27", "Hospital Administration", "Introduction and Overview", "text",
     "Basics of Hospital Administration – Study Material.pdf", "2026-12-02",
     [("Chapter 1", "Introduction to Hosp. Admin"), ("Chapter 2", "Types of Hospitals"),
      ("Chapter 3", "Org Struct. of Hospitals"),
      ("Chapter 4", "Roles & Responsibilities of Hospital Admin")]),
    ("2026-27", "Digital Systems in Healthcare", "Introduction and Overview", "text",
     "Digital Systems in Health Care — Student Reference Handbook.pdf", "2026-12-07",
     [("Chapter 1.1", "Introduction - Overview"), ("Chapter 1.2", "Major Digital Systems Used in India"),
      ("Chapter 1.3", "Digital Health Initiatives in India"), ("Chapter 1.4", "Advantages and Risks"),
      ("Chapter 1.5", "Role of Hospital Admins"), ("Chapter 1.6", "Manual vs Digital Hospitals"),
      ("Chapter 1.7", "Quick Revision and Practice")]),
    ("2026-27", "Digital Systems in Healthcare", "Telemedicine and AI in Healthcare", "text",
     "Telemedicine and Artificial Intelligence in Health Care - Student Reference Handbook.pdf",
     "2026-12-10",
     [("Chapter 2.1", "Types of Telemedicine"), ("Chapter 2.2", "Remote Patient Monitoring"),
      ("Chapter 2.3", "Advantages and Disadvantages of Telemedicine"), ("Chapter 2.4", "AI in Healthcare"),
      ("Chapter 2.5", "Role of Hosp. Admin in AI Systems"),
      ("Chapter 2.6", "Difference between Telemedicine and AI"), ("Chapter 2.7", "QA Discussion")]),
]


def init_db():
    Base.metadata.create_all(engine)
    with Session(engine) as s:
        if s.scalar(select(Faculty.id).limit(1)) is not None:
            return
        fac = {n: Faculty(name=n) for n in FACULTY_SEED}
        s.add_all(fac.values())
        s.flush()
        for batch, subj, mname, mtype, mval, d, chs in SARADA_SEED:
            m = Module(faculty_id=fac["Ms Sarada"].id, month="2026-12", batch=batch, subject=subj,
                       module_name=mname, material_type=mtype, material_value=mval)
            m.chapters = [Chapter(position=i, chapter=c, topic=t, hours=H, date=date.fromisoformat(d))
                          for i, (c, t) in enumerate(chs)]
            s.add(m)
        s.commit()


# ---------- schemas ----------
class FacultyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class ChapterIn(BaseModel):
    chapter: str = ""
    topic: str = Field(min_length=1)
    hours: str = ""
    date: date


class ModuleIn(BaseModel):
    faculty_id: int
    month: str = Field(pattern=r"^\d{4}-\d{2}$")
    batch: str = ""
    subject: str = Field(min_length=1, max_length=200)
    module_name: str = Field(min_length=1, max_length=200)
    material_type: str = "text"
    material_value: str = ""
    chapters: List[ChapterIn] = Field(min_length=1)

    @field_validator("material_type")
    @classmethod
    def _mt(cls, v):
        if v not in ("link", "text"):
            raise ValueError("material_type must be 'link' or 'text'")
        return v

    @field_validator("material_value")
    @classmethod
    def _mv(cls, v, info):
        v = v.strip()
        if info.data.get("material_type") == "link" and v and not v.lower().startswith(("http://", "https://")):
            raise ValueError("Study material link must start with http:// or https://")
        return v


def module_out(m: Module) -> dict:
    return {
        "id": m.id, "faculty_id": m.faculty_id, "month": m.month, "batch": m.batch,
        "subject": m.subject, "module_name": m.module_name,
        "material_type": m.material_type, "material_value": m.material_value,
        "chapters": [{"chapter": c.chapter, "topic": c.topic, "hours": c.hours,
                      "date": c.date.isoformat()} for c in m.chapters],
    }


# ---------- app ----------
app = FastAPI(title="Monthly Portion Completion Report")
STATIC = Path(__file__).parent / "static"


@app.on_event("startup")
def _startup():
    init_db()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/healthz")
def health():
    return {"ok": True}


@app.get("/api/faculty")
def list_faculty():
    with Session(engine) as s:
        return [{"id": f.id, "name": f.name} for f in s.scalars(select(Faculty).order_by(Faculty.id))]


@app.post("/api/faculty", status_code=201)
def add_faculty(body: FacultyIn):
    name = body.name.strip()
    with Session(engine) as s:
        existing = s.scalar(select(Faculty).where(Faculty.name == name))
        if existing:
            return {"id": existing.id, "name": existing.name}
        f = Faculty(name=name)
        s.add(f)
        s.commit()
        return {"id": f.id, "name": f.name}


@app.get("/api/modules")
def list_modules(faculty_id: int = Query(...), month: str = Query(..., pattern=r"^\d{4}-\d{2}$")):
    with Session(engine) as s:
        q = (select(Module).where(Module.faculty_id == faculty_id, Module.month == month)
             .options(selectinload(Module.chapters)).order_by(Module.id))
        return [module_out(m) for m in s.scalars(q)]


def _apply(m: Module, body: ModuleIn):
    m.faculty_id, m.month, m.batch = body.faculty_id, body.month, body.batch.strip()
    m.subject, m.module_name = body.subject.strip(), body.module_name.strip()
    m.material_type, m.material_value = body.material_type, body.material_value
    m.chapters = [Chapter(position=i, chapter=c.chapter.strip(), topic=c.topic.strip(),
                          hours=c.hours.strip(), date=c.date) for i, c in enumerate(body.chapters)]


@app.post("/api/modules", status_code=201)
def create_module(body: ModuleIn):
    with Session(engine) as s:
        if not s.get(Faculty, body.faculty_id):
            raise HTTPException(404, "Faculty not found")
        m = Module()
        _apply(m, body)
        s.add(m)
        s.commit()
        s.refresh(m)
        return module_out(m)


@app.put("/api/modules/{module_id}")
def update_module(module_id: int, body: ModuleIn):
    with Session(engine) as s:
        m = s.get(Module, module_id)
        if not m:
            raise HTTPException(404, "Module not found")
        _apply(m, body)
        s.commit()
        s.refresh(m)
        return module_out(m)


@app.delete("/api/modules/{module_id}", status_code=204)
def delete_module(module_id: int):
    with Session(engine) as s:
        m = s.get(Module, module_id)
        if not m:
            raise HTTPException(404, "Module not found")
        s.delete(m)
        s.commit()
