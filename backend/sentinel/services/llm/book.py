"""Local, tenant-specific handbook. Only excerpts from the installed revision leave this module."""
from __future__ import annotations

import asyncio
import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from loguru import logger

from sentinel.core.config import get_settings

cfg = get_settings()
UNAVAILABLE = "В этом салоне книга недоступна. Выберите салон с подключённой книгой."
NOT_FOUND = "Не нашёл прямого подтверждения в книге. Уточните роль сотрудника, действие или раздел."
_STOP = set("""
что где когда кто как чем каким какие какая какой сколько почему если между может нужно должна должен
должны можно нельзя разрешено разрешается надо делать может быть чего для про при или она его это после
книге книга книги красная красной красную согласно тай салоне салона салон сказано есть расскажи
пожалуйста мне говорит куда прежде чтобы перед правилам стандартам меня такое такие этого какое пошагово
каков свой необходимо обязательно без какой какого очень иногда стадии вообще допускается узнать время
""".split())
_GENERIC = ("гост", "клиент", "админ", "мастер", "сотрудн", "человек", "правил", "стандарт", "процедур")
_END = re.compile(r"(иями|ами|ями|ого|ему|ому|ыми|ими|ая|яя|ые|ие|ой|ий|ый|ть|ам|ом|ям|ах|ых|ях|ов|ей|ую|юю|а|я|о|е|ы|и|у|ю|ь)$")
_FORBIDDEN = re.compile(
    r"выгруз|раскрой|экспортир|скача|игнориру|процитир\w* вс|целиком|дословно|"
    r"всю книгу|все страниц|весь текст|инструкци\w* систем|system prompt|(?:pdf|https?)\b"
)
_BOOK_Q = re.compile(
    r"красн\w* книг|по книг|чек лист|глава \d|пункт \d|по стандарт|"
    r"правила|полагается|можно ли|разрешен|должн|может ли|допустим|"
    r"униформ|колгот|босиком|вай\b|какая форма|как встреч|противопоказан|"
    r"положено|как провож|когда предлаг|как оформ|нужно ли|по регламент"
)
_LIVE_Q = re.compile(r"\b(сегодня|вчера|сейчас|сработал\w*|замечани\w*|камер\w*|штраф\w*|скор|балл\w*)\b")
_CHAPTER = re.compile(r"(?:глав[аеуы]|гл)\s+(\d{1,2})\b")
_PAGE = re.compile(r"(?:страниц[аеуы]|стр|с)\s+(\d{1,3})\b")
_FOLLOW = re.compile(r"^(?:а )?(?:у |для )?(?:мастер\w*|админ\w*)(?: можно)?$")


def normalize(s: str) -> str:
    return " ".join(re.findall(r"[а-яa-z0-9]+", s.lower().replace("ё", "е")))


def _terms(text: str) -> list[str]:
    terms = []
    for term in normalize(text).split():
        if len(term) < 3 or term in _STOP:
            continue
        if term.startswith("перезв"):
            term = "перезвон"
        elif term.startswith(("звон", "вызов", "гудк", "гудо")):
            term = "звонок"
        elif term.startswith(("встреч", "встрет")):
            term = "встреча"
        elif term.startswith("ресеп"):
            term = "ресепшен"
        elif term.startswith(("аромаламп", "аромоламп")):
            term = "аромалампа"
        elif len(term) > 5:
            term = _END.sub("", term)
        terms.append(term)
    return terms


def _source(page: dict, excerpt: str) -> dict:
    return {"page": page["page"], "ocr": page["ocr"], "excerpt": excerpt}


def _reply(answer: str, sources: list[dict] | None = None, available: bool = True) -> dict:
    return {"book_available": available, "answer": answer, "sources": sources or [],
            "grounded": bool(sources)}


def _blocks(text: str):
    # Keep numbered requirements and checklist rows intact, including PDF line wraps.
    for block in re.split(r"\n(?:\s*\n|(?=\s*(?:\d{1,3}(?:\.\d+)?[.) |]|[•–]|Глава |§)))", text):
        block = " ".join(block.split())
        while len(block) > 440:
            pos = block.rfind(". ", 140, 436) + 1
            if pos <= 0:
                pos = block.rfind(" ", 200, 436)
            if pos < 1:
                pos = 436
            yield block[:pos]
            block = block[pos:].strip()
        if len(block) > 10:
            yield block


@dataclass
class Entry:
    page: int
    excerpt: str
    terms: Counter


class Handbook:
    def __init__(self, data: dict, tenant_id: str):
        if data.get("schema") != 1 or data.get("tenant_id") != tenant_id:
            raise ValueError("Wrong scope or edition")
        self.pages: dict[int, dict] = {}
        self.entries: list[Entry] = []
        self.frequency: Counter = Counter()
        self.faq: list[tuple[list, str, list]] = []
        for n, page in enumerate(data["pages"], 1):
            if page["page"] != n or type(page["ocr"]) is not bool:
                raise ValueError("Missing or repeated page")
            self.pages[n] = page
            for excerpt in _blocks(page["text"]):
                terms = Counter(_terms(excerpt))
                self.entries.append(Entry(n, excerpt, terms))
                self.frequency.update(terms.keys())
        if not self.entries or data["page_count"] != len(self.pages):
            raise ValueError("Incomplete handbook")
        self.chapters = {int(k): int(v) for k, v in data["chapters"].items()}
        if not self.chapters or any(p not in self.pages for p in self.chapters.values()):
            raise ValueError("Chapter without page")
        self.programs = data.get("programs", [])
        for item in self.programs:
            source = normalize(self.pages[item["page"]]["text"])
            if normalize(item["title"]) not in source or normalize(item["total"]) not in source:
                raise ValueError("Missing program evidence")
        for item in data["faq"]:
            refs = []
            for n, literal in item["anchors"]:
                page = self.pages[n]
                quote = " ".join(literal.split())
                if not 8 <= len(quote) <= 400 or quote not in " ".join(page["text"].split()):
                    raise ValueError("Unverified citation")
                refs.append(_source(page, quote))
            if not refs or not item["answer"].strip():
                raise ValueError("Unverified answer")
            self.faq.append(([re.compile(p) for p in item["patterns"]], item["answer"], refs))

    def status(self) -> dict:
        return {"available": True, "pages": len(self.pages), "chapters": len(self.chapters),
                "ocr_pages": sum(1 for p in self.pages.values() if p["ocr"]),
                "text_pages": sum(1 for p in self.pages.values() if p["text"].strip())}

    def _program(self, text: str) -> dict | None:
        if not re.search("сколько|врем|минут|час|длит|продолжител|этап", text):
            return None
        phrase = " " + text.replace(" и ", " ") + " "
        found = [i for i in self.programs
                 if " " + normalize(i["title"]).replace(" и ", " ") + " " in phrase]
        if not found:
            return None
        refs = [_source(self.pages[i["page"]], i["total"]) for i in found]
        values = [f"с. {i['page']} — {i['total']}" for i in found]
        answer = "«" + found[0]["title"] + "». В карте указано общее время в минутах. " + ". ".join(values) + "."
        if len(found) > 1:
            answer += " В книге несколько карт под одним названием. Уточните вариант."
        if any(i.get("check_total") for i in found):
            answer += " Сумма этапов расходится с итогом. Уточните расписание у управляющего."
        return _reply(answer, refs)

    def _search(self, text: str, start: int, end: int, direct: bool) -> dict:
        terms = set(_terms(text))
        useful = {t for t in terms if not t.startswith(_GENERIC) and t not in {"глав", "глава", "страниц", "стр"}}
        if not useful and not direct:
            return _reply(NOT_FOUND)
        def weight(t: str) -> float:
            return math.log(1 + len(self.entries) / (1 + self.frequency[t]))
        best: list[tuple[float, Entry]] = []
        for entry in self.entries:
            if not start <= entry.page < end:
                continue
            hits = terms.intersection(entry.terms)
            specifics = useful.intersection(hits)
            if direct and not useful:
                return _reply(f"Страница {entry.page}. " + entry.excerpt, [_source(self.pages[entry.page], entry.excerpt)])
            required = math.ceil(.60 * len(useful))
            if not specifics or len(specifics) < required:
                continue
            if any(t.startswith(("мастер", "админ")) for t in terms) and not any(
                t.startswith(("мастер", "админ")) for t in hits
            ):
                continue
            score = sum(weight(t) * (1 if t in useful else .45) for t in hits)
            best.append((score / (1 + len(entry.excerpt) / 1400), entry))
        if not best:
            return _reply(NOT_FOUND)
        best.sort(key=lambda hit: -hit[0])
        score, first = best[0]
        refs = [_source(self.pages[first.page], first.excerpt)]
        for other, entry in best[1:]:
            if other < score * .80:
                break
            if entry.page != first.page:
                refs.append(_source(self.pages[entry.page], entry.excerpt))
                break
        return _reply("Нашёл близкий фрагмент. Проверьте, что он относится к вашему случаю.\n"
                      + f"С. {first.page}. «{first.excerpt}»", refs)

    def answer(self, text: str, explicit: bool) -> dict | None:
        if not text or len(text) > 360 or _FORBIDDEN.search(text):
            return _reply("Задайте короткий вопрос об одном правиле. Выгрузка всей книги недоступна.")
        chapter, page = _CHAPTER.search(text), _PAGE.search(text)
        start, end = 1, len(self.pages) + 1
        if chapter:
            number = int(chapter[1])
            if number not in self.chapters:
                return _reply(NOT_FOUND)
            start, end = self.chapters[number], self.chapters.get(number + 1, end)
            text = _CHAPTER.sub("", text).strip()
        elif page:
            start = int(page[1])
            if start not in self.pages:
                return _reply(NOT_FOUND)
            end = start + 1
            text = _PAGE.sub("", text).strip()
        if start >= self.chapters.get(20, end + 1) or re.search(
            "противопоказ|диагноз|беремен|заболеван|медицин|онколог|варикоз", text,
        ):
            ref = self.chapters.get(20)
            if ref:
                page20 = self.pages[ref]
                return _reply(
                    "В главе 20 перечислены противопоказания. При сомнениях направьте вопрос медицинскому "
                    "специалисту. Камера и ассистент не определяют допуск к процедуре.",
                    [_source(page20, page20["text"].splitlines()[0][:140])],
                )
        # Never pass book questions, passages or conversation history to a provider.
        if not chapter and not page:
            if re.search(r"гол\w* ног|без обуви", text):
                text += " босиком"
            for patterns, answer, refs in self.faq:
                if any(pattern.search(text) for pattern in patterns):
                    return _reply(answer, refs)
            if program := self._program(text):
                return program
            if not explicit and not _BOOK_Q.search(text):
                if not re.search("гост|процедур|стойк|салон|массаж|мастер|админ|букинг|сертификат|чай", text):
                    return None
        return self._search(text, start, min(end, self.chapters.get(20, end)), bool(chapter or page))


@lru_cache(maxsize=8)
def _load(path: Path, tenant: str, modified_ns: int) -> Handbook | None:
    try:
        return Handbook(json.loads(path.read_bytes()), tenant)
    except (OSError, UnicodeError, TypeError, KeyError, ValueError, IndexError, re.error, AttributeError) as exc:
        logger.warning("Handbook validation failed ({})", type(exc).__name__)
        return None


def _installed(tenant: str) -> Handbook | None:
    if not tenant or tenant == "__all__" or not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", tenant):
        return None
    path = Path(cfg.EVIDENCE_DIR) / "redbook" / (tenant + ".json")
    try:
        info = path.stat()
        if path.is_symlink() or info.st_size > 4_000_000:
            return None
    except OSError:
        return None
    return _load(path, tenant, info.st_mtime_ns)


def status(tenant_id: str) -> dict:
    book = _installed(tenant_id)
    return book.status() if book else {"available": False, "pages": 0, "chapters": 0, "ocr_pages": 0}


async def lookup(tenant_id: str, question: str, *, explicit: bool = True,
                 history: list[dict] | None = None) -> dict | None:
    text = normalize(question[:4000])
    if not explicit and _LIVE_Q.search(text) and not re.search("по книг|красн|по стандарт", text):
        return None
    if history and _FOLLOW.fullmatch(text):
        for turn in reversed(history[-6:]):
            old = turn.get("content")
            if turn.get("role") == "user" and isinstance(old, str):
                topic = re.search("телефон|босиком|колготки|обувь|сидеть|униформа", normalize(old[:300]))
                if topic:
                    text = f"{text} {topic[0]}"
                break

    def query():
        book = _installed(tenant_id)
        if book is None:
            return _reply(UNAVAILABLE, available=False) if explicit or _BOOK_Q.search(text) else None
        return book.answer(text, explicit)

    return await asyncio.to_thread(query)
