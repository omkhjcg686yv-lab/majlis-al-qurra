"""مخزن نتائج الامتحان: ملف JSONL دائم على القرص، ونسخة في الذاكرة للقراءة السريعة.

الكتابة تُثبَّت على القرص (fsync) قبل الرد، فلا تضيع نتيجة إن أُعيد تشغيل الخدمة،
والقراءة لا تغيّر شيئًا: نفس المؤشر يعطي نفس الصفوف دائمًا.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
from pathlib import Path

logger = logging.getLogger(__name__)

MAX_ROWS_IN_MEMORY = 50_000


def _writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write-probe"
        probe.write_text("x", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def data_dir() -> Path:
    """أول مجلد قابل للكتابة: /data ثم data ثم /tmp."""
    candidates = []
    env = (os.getenv("EXAM_DATA_DIR") or "").strip()
    if env:
        candidates.append(Path(env))
    candidates += [Path("/data"), Path("data"), Path("/tmp/majlis-exam")]
    for directory in candidates:
        if _writable(directory):
            return directory
    return Path("/tmp")


_TOKEN: str | None = None
TOKEN_FILE = "exam_results_token.txt"


def token_path() -> Path:
    return data_dir() / TOKEN_FILE


def get_token() -> str:
    """سر قراءة النتائج: من البيئة إن وُجد، وإلا سرّ محفوظ على القرص يبقى ثابتًا.

    يُولَّد مرة واحدة فقط ويُكتب في ملف داخل مجلد البيانات بصلاحية ٦٠٠، فيبقى
    نفسه بعد إعادة التشغيل. لا يُسجَّل في اللوج ولا يُعلَن على المرحّل؛ يصل
    للمالك في رسالة عند الإقلاع.
    """
    global _TOKEN
    env = (os.getenv("EXAM_RESULTS_TOKEN") or "").strip()
    if env:
        return env
    if _TOKEN:
        return _TOKEN
    path = token_path()
    try:
        saved = path.read_text(encoding="utf-8").strip()
    except OSError:
        saved = ""
    if saved:
        _TOKEN = saved
        return _TOKEN
    _TOKEN = secrets.token_urlsafe(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_TOKEN, encoding="utf-8")
        os.chmod(path, 0o600)
        logger.info("exam results token generated and stored at %s", path)
    except OSError as exc:
        logger.warning("could not store the exam results token (%s); it will change on restart", exc)
    return _TOKEN


class ResultStore:
    """صفوف النتائج بترتيب الوصول، بمعرّف متزايد لا يتكرر."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (data_dir() / "exam_results.jsonl")
        self._lock = asyncio.Lock()
        self._rows: list[dict] = []
        self._next_id = 1
        self._load()

    def _load(self) -> None:
        try:
            with self.path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(row, dict) or "id" not in row:
                        continue
                    self._rows.append(row)
                    try:
                        self._next_id = max(self._next_id, int(row["id"]) + 1)
                    except (TypeError, ValueError):
                        continue
        except FileNotFoundError:
            return
        except OSError:
            logger.exception("could not read stored exam results")
            return
        if len(self._rows) > MAX_ROWS_IN_MEMORY:
            self._rows = self._rows[-MAX_ROWS_IN_MEMORY:]

    async def add(self, data: dict, submitted_at: str) -> dict:
        async with self._lock:
            row = {"id": self._next_id, **data, "submitted_at": submitted_at}
            self._next_id += 1
            self._rows.append(row)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                    handle.flush()
                    os.fsync(handle.fileno())
            except OSError:
                # الصف محفوظ في الذاكرة، والقراءة تبقى ممكنة في هذه الجلسة
                logger.exception("could not persist an exam result row")
            return row

    def _identity(self, row: dict) -> tuple:
        """مفتاح التكرار: نفس الطالب ونفس الامتحان ونفس الدرجة."""
        return (
            str(row.get("name", "")).strip(),
            str(row.get("phone", "")).strip(),
            str(row.get("exam", "")).strip(),
            row.get("score"),
            row.get("total"),
        )

    async def import_rows(self, rows: list[dict]) -> tuple[int, int, int]:
        """يرجّع صفوفًا محفوظة خارج الحاوية بعد deploy، بلا تكرار ويصحّح التاريخ.

        يعيد (مضاف، محدَّث، متخطى). الصف الموجود بنفس المفتاح لا يُضاف ثانيًا،
        لكن إن جاء بـ submitted_at مختلف يُصحَّح تاريخه — وهذا هو الغرض من
        إعادة الاستيراد بعد ديبلوي مسح التواريخ.
        """
        async with self._lock:
            index = {self._identity(row): row for row in self._rows}
        imported = updated = skipped = 0
        for row in rows:
            key = self._identity(row)
            stamp = str(row.get("submitted_at") or "").strip()
            existing = index.get(key)
            if existing is not None:
                if stamp and existing.get("submitted_at") != stamp:
                    existing["submitted_at"] = stamp
                    updated += 1
                else:
                    skipped += 1
                continue
            data = {k: row.get(k) for k in ("name", "phone", "exam", "score", "total")}
            created = await self.add(data, stamp)
            index[key] = created
            imported += 1
        if updated:
            self._rewrite()
        return imported, updated, skipped

    async def delete(self, row_id: int) -> bool:
        """يحذف صفًا واحدًا بالمعرّف ويكتب الملف فورًا، فالحذف يبقى بعد restart."""
        async with self._lock:
            for index, row in enumerate(self._rows):
                try:
                    same = int(row.get("id")) == int(row_id)
                except (TypeError, ValueError):
                    continue
                if not same:
                    continue
                del self._rows[index]
                self._rewrite()
                return True
        return False

    def _rewrite(self) -> None:
        """يعيد كتابة الملف كاملًا بعد تصحيح تواريخ صفوف موجودة."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            with tmp.open("w", encoding="utf-8") as handle:
                for row in self._rows:
                    handle.write(json.dumps(row, ensure_ascii=False) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            tmp.replace(self.path)
        except OSError:
            logger.exception("could not rewrite stored exam results")

    def rows_since(self, cursor_id: int, limit: int) -> list[dict]:
        out: list[dict] = []
        for row in self._rows:
            try:
                if int(row["id"]) <= cursor_id:
                    continue
            except (TypeError, ValueError, KeyError):
                continue
            out.append(row)
            if len(out) >= limit:
                break
        return out

    def rows_after_time(self, iso_time: str, limit: int) -> list[dict]:
        out = [row for row in self._rows if str(row.get("submitted_at", "")) > iso_time]
        return out[:limit]

    def __len__(self) -> int:
        return len(self._rows)

    @property
    def last_id(self) -> int:
        return self._rows[-1]["id"] if self._rows else 0
