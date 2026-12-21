"use client";

import { useEffect, useRef, useState } from "react";
import * as Dialog from "@radix-ui/react-dialog";
import { motion, useReducedMotion } from "framer-motion";
import {
  ArrowUp,
  ArrowUpRight,
  BookOpen,
  ChevronDown,
  LoaderCircle,
  Mic,
  MicOff,
  Sparkles,
  Video,
  Volume2,
  X,
} from "lucide-react";
import { chatApi, type ChatMessage } from "@/lib/api";

type Props = { onClose: () => void; tenantId?: string };
type Mode = "auto" | "book";
type Book = Awaited<ReturnType<typeof chatApi.bookStatus>>;
type Reply = Awaited<ReturnType<typeof chatApi.ask>>;
type Turn = { question: string; reply: Reply };

const examples = {
  auto: [
    "Какие замечания были сегодня?",
    "Как проверить замечание о пустом ресепшене?",
    "Что означает статус «На проверке»?",
  ],
  book: [
    "Когда администратор может отойти от стойки?",
    "Как встречать гостя, который пришёл впервые?",
    "Когда предлагают чай после процедуры?",
  ],
};

function history(turns: Turn[], mode: Mode): ChatMessage[] {
  // Never send extracted passages back as context for a general AI question.
  return turns
    .filter(({ reply }) => mode === "book" || (!reply.sources?.length && !reply.grounded))
    .slice(-3)
    .flatMap<ChatMessage>(({ question, reply }) => [
      { role: "user", content: question.slice(0, 500) },
      { role: "assistant", content: reply.answer.slice(0, 800) },
    ]);
}

export function ChatDrawer(props: Props) {
  return <Assistant key={props.tenantId || ""} {...props} />;
}

function Assistant({ onClose, tenantId }: Props) {
  const drawer = useRef<HTMLElement>(null);
  const [book, setBook] = useState<Book>();
  const [mode, setMode] = useState<Mode>("auto");
  const [unavailable, setUnavailable] = useState(false);
  const reduceMotion = useReducedMotion();
  useEffect(() => {
    // On mobile the keyboard can pan and shrink the visible area without changing 100dvh.
    const viewport = window.visualViewport;
    if (!viewport) return;
    let frame = 0;
    function measure() {
      const panel = drawer.current;
      if (!viewport || !panel || Math.abs(viewport.scale - 1) > 0.01 || !viewport.height) return;
      panel.style.top = `${viewport.offsetTop}px`;
      panel.style.height = `${viewport.height}px`;
      panel.classList.toggle("chatKeyboardOpen", window.innerHeight - viewport.height > 100);
    }
    function update() {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(measure);
    }
    update();
    viewport.addEventListener("resize", update);
    viewport.addEventListener("scroll", update);
    return () => {
      cancelAnimationFrame(frame);
      viewport.removeEventListener("resize", update);
      viewport.removeEventListener("scroll", update);
    };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    chatApi.bookStatus(tenantId, controller.signal).then(
      (status) => {
        if (!controller.signal.aborted && status.available) setBook(status);
      },
      () => {
        // A missing index or an unavailable status endpoint must not block ordinary questions.
      },
    );
    return () => controller.abort();
  }, [tenantId]);
  function bookUnavailable() {
    setMode("auto");
    setUnavailable(true);
  }
  const enabled = book && !unavailable;
  return (
    <Dialog.Root open onOpenChange={(open) => !open && onClose()}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-slate-950/25" />
        <Dialog.Content asChild>
          <motion.aside
            ref={drawer}
            initial={reduceMotion ? false : { x: "100%" }}
            animate={{ x: 0 }}
            transition={{ duration: 0.22, ease: "easeOut" }}
            className="chatDrawer fixed right-0 top-0 z-50 flex h-dvh w-full max-w-[474px] flex-col bg-white shadow-2xl outline-none sm:rounded-l-3xl"
          >
            <header className="shrink-0 border-b border-slate-200 px-4 py-4 sm:px-6 sm:py-5">
              <div className="row">
                <div className="chatHeading flex items-center gap-2.5">
                  <span className="grid size-10 place-items-center rounded-xl bg-indigo-50 text-indigo-600">
                    <Sparkles size={21} />
                  </span>
                  <Dialog.Title>Ассистент Sentinel</Dialog.Title>
                </div>
                <Dialog.Close className="square" aria-label="Закрыть чат">
                  <X size={20} />
                </Dialog.Close>
              </div>
              <Dialog.Description className="sr-only">
                Диалог не сохраняется при закрытии окна или смене салона.
              </Dialog.Description>
              {enabled && (
                <div
                  className="chatModes mt-4 grid grid-cols-2 gap-1 rounded-xl bg-slate-100 p-1"
                  role="group"
                  aria-label="Режим вопросов"
                >
                  {(["auto", "book"] as const).map((value) => (
                    <button
                      key={value}
                      className="flex min-h-10 items-center justify-center gap-1.5 rounded-lg text-[13px] font-semibold text-slate-600 aria-pressed:bg-white aria-pressed:text-blue-700 aria-pressed:shadow-sm"
                      aria-pressed={mode === value}
                      onClick={() => setMode(value)}
                    >
                      {value === "auto" ? (
                        <Sparkles size={16} />
                      ) : (
                        <BookOpen size={16} className="text-rose-600" />
                      )}
                      {value === "auto" ? "Ассистент" : "Красная книга"}
                    </button>
                  ))}
                </div>
              )}
              {!tenantId && !enabled && (
                <p className="chatHint mt-3 text-sm text-slate-600">
                  Для поиска по Красной книге выберите салон в меню.
                </p>
              )}
              {unavailable && (
                <p className="mt-3 text-sm text-amber-900" role="status">
                  Поиск по книге сейчас недоступен. Открыт обычный чат.
                </p>
              )}
            </header>
            <Conversation
              mode="auto"
              active={mode === "auto"}
              tenantId={tenantId}
              onUnavailable={enabled ? bookUnavailable : undefined}
            />
            {enabled && (
              <Conversation
                mode="book"
                book={book}
                active={mode === "book"}
                tenantId={tenantId}
                onUnavailable={bookUnavailable}
              />
            )}
          </motion.aside>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function CameraNote() {
  return (
    <details className="group rounded-xl border border-blue-100 bg-blue-50/60 px-3.5 text-[13px] text-slate-700">
      <summary className="flex min-h-11 items-center gap-2 font-semibold text-blue-800">
        <Video size={16} />
        Что умеет камера
        <ChevronDown size={16} className="ml-auto group-open:rotate-180" />
      </summary>
      <p className="pb-3 leading-relaxed">
        В размеченных зонах ИИ может заметить долгое ожидание гостя или отсутствие сотрудника за стойкой. По
        снимку нельзя установить причину отсутствия или содержание разговора. Проверьте кадры и обстоятельства
        вручную.
      </p>
    </details>
  );
}

function Welcome({ mode, book, ask }: { mode: Mode; book?: Book; ask: (question: string) => void }) {
  return (
    <section className="space-y-4">
      {book ? (
        <>
          <div className="rounded-2xl border border-rose-100 bg-linear-to-br from-rose-50 to-white p-4">
            <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-rose-800">
              <BookOpen size={18} />
              Красная книга Вай Тай
            </div>
            <p className="text-sm leading-relaxed">
              Локальный поиск по стандартам без вызова языковой модели. Откройте выдержку, чтобы сверить ответ
              с текстом книги.
            </p>
            <p className="mt-3 text-xs text-slate-600">
              Глав в поиске — {book.chapters} · Страниц — {book.pages}
              {book.ocr_pages > 0 && " · Из сканов — " + book.ocr_pages}
            </p>
          </div>
          <p className="text-sm text-slate-600">
            Для разбора конкретного случая нужны кадры и пояснения сотрудников.
          </p>
          <CameraNote />
        </>
      ) : (
        <div>
          <h3>Чем помочь?</h3>
          <p className="mt-2 text-sm leading-relaxed text-slate-600">
            Задайте вопрос о работе салона или выберите один из примеров.
          </p>
        </div>
      )}
      <div className="space-y-2">
        <p className="text-xs font-semibold text-slate-500">Примеры вопросов</p>
        {examples[mode].map((question) => (
          <button
            key={question}
            className="flex w-full items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-3.5 py-3 text-left text-sm text-slate-800 hover:border-blue-200 hover:bg-blue-50"
            onClick={() => ask(question)}
          >
            {question}
            <ArrowUpRight size={17} className="text-blue-600" />
          </button>
        ))}
      </div>
    </section>
  );
}

function Answer({ reply, mode }: { reply: Reply; mode: Mode }) {
  const sources = reply.sources?.filter((s) => s.page > 0 && s.excerpt?.trim()) || [];
  const aboutBook = mode === "book" || sources.length > 0 || reply.grounded === true;
  const hasEvidence = reply.grounded === true && sources.length > 0;
  return (
    <article className="mt-4 space-y-3">
      <div className="flex items-center gap-2 text-xs font-semibold text-slate-600">
        {aboutBook ? (
          <BookOpen size={16} className="text-rose-600" />
        ) : (
          <Sparkles size={16} className="text-blue-600" />
        )}
        {aboutBook ? (hasEvidence ? "Ответ по книге" : "Нужна ручная проверка") : "Ассистент"}
        {!aboutBook && typeof window !== "undefined" && "speechSynthesis" in window && (
          <button
            className="ml-auto rounded-lg p-2 text-slate-500 hover:bg-slate-100"
            aria-label="Озвучить ответ"
            onClick={() => {
              window.speechSynthesis.cancel();
              const utterance = new SpeechSynthesisUtterance(reply.answer.slice(0, 1000));
              utterance.lang = "ru-RU";
              window.speechSynthesis.speak(utterance);
            }}
          >
            <Volume2 size={16} />
          </button>
        )}
      </div>
      <p className="whitespace-pre-wrap text-sm leading-relaxed wrap-anywhere">{reply.answer}</p>
      {sources.length > 0 && (
        <div className="space-y-2">
          <p className="text-xs font-semibold text-slate-600">
            {hasEvidence ? "Слова книги" : "Похожие фрагменты для сверки"}
          </p>
          {sources.map((source, i) => (
            <details key={i} className="group rounded-xl border border-rose-100 bg-white text-sm">
              <summary className="list-none px-3.5 py-3 [&::-webkit-details-marker]:hidden">
                <span className="flex items-center gap-2 font-semibold text-rose-800">
                  <BookOpen size={15} />
                  Страница {source.page}
                  {source.ocr && <span className="text-xs font-normal text-slate-500">Скан</span>}
                  <ChevronDown size={16} className="ml-auto group-open:rotate-180" />
                </span>
                <span className="mt-2 line-clamp-2 text-[13px] leading-5 text-slate-600 wrap-anywhere group-open:hidden">
                  {source.excerpt}
                </span>
              </summary>
              <blockquote className="mx-3.5 mb-3.5 border-l-2 border-rose-200 pl-3 whitespace-pre-wrap text-[13px] leading-relaxed wrap-anywhere">
                {source.excerpt}
              </blockquote>
              {source.ocr && (
                <p className="px-3.5 pb-3.5 text-xs text-slate-600">
                  Текст распознан со скана. Возможны ошибки, сверьтесь с оригиналом.
                </p>
              )}
            </details>
          ))}
        </div>
      )}
      {aboutBook && <CameraNote />}
    </article>
  );
}

type Recognition = {
  lang: string;
  onresult: (event: { results: { transcript: string }[][] }) => void;
  onerror: (event: { error: string }) => void;
  onend: () => void;
  start: () => void;
  abort: () => void;
};
type SpeechWindow = Window & {
  SpeechRecognition?: new () => Recognition;
  webkitSpeechRecognition?: new () => Recognition;
};

function Conversation({
  active,
  mode,
  book,
  tenantId,
  onUnavailable,
}: {
  active: boolean;
  mode: Mode;
  book?: Book;
  tenantId?: string;
  onUnavailable?: () => void;
}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [pending, setPending] = useState("");
  const [error, setError] = useState("");
  const [recording, setRecording] = useState(false);
  const request = useRef<AbortController | null>(null);
  const speech = useRef<Recognition | null>(null);
  const log = useRef<HTMLDivElement>(null);
  const latest = useRef<HTMLDivElement>(null);
  const shown = useRef("");

  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (!active) return;
    return () => {
      speech.current?.abort();
      speech.current = null;
      if (mode === "auto" && "speechSynthesis" in window) window.speechSynthesis.cancel();
    };
  }, [active, mode]);
  useEffect(() => {
    const container = log.current;
    const turn = latest.current;
    const revision = `${turns.length}:${!!pending}`;
    if (!active || !container || !turn || shown.current === revision) return;
    shown.current = revision;
    // Only the conversation scrolls. A long question should not hide the start of the reply.
    const reply = turn.querySelector<HTMLElement>("article, [role=status]");
    const top =
      reply && reply.offsetTop - turn.offsetTop > container.clientHeight / 2
        ? reply.offsetTop - Math.min(48, container.clientHeight / 5)
        : turn.offsetTop - 16;
    container.scrollTop = Math.max(0, top);
  }, [pending, turns.length, active]);

  async function ask(raw: string) {
    const question = raw.trim();
    if (!question || request.current) return;
    speech.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setError("");
    setInput("");
    setPending(question);
    try {
      const reply = await chatApi.ask(question, history(turns, mode), mode, tenantId, controller.signal);
      if (controller.signal.aborted) return;
      if (reply.book_available === false) {
        onUnavailable?.();
        if (mode === "book") return;
      }
      if (!reply.answer?.trim()) throw new Error();
      setTurns((prev) => [...prev, { question, reply }]);
    } catch {
      if (!controller.signal.aborted) {
        setInput(question);
        setError("Не удалось получить ответ. Отправьте вопрос ещё раз.");
      }
    } finally {
      if (!controller.signal.aborted) {
        request.current = null;
        setPending("");
      }
    }
  }

  function dictate() {
    if (speech.current) {
      speech.current.abort();
      return;
    }
    const browser = window as SpeechWindow;
    const Recognition = browser.SpeechRecognition || browser.webkitSpeechRecognition;
    if (!Recognition) return setError("В этом браузере нет голосового ввода. Напишите вопрос.");
    setError("");
    try {
      const recognition = new Recognition();
      recognition.lang = "ru-RU";
      recognition.onresult = (event) => {
        if (speech.current === recognition) setInput(event.results[0][0].transcript.slice(0, 4000));
      };
      recognition.onerror = (event) => {
        if (event.error !== "aborted") setError("Речь не распознана. Проверьте доступ к микрофону.");
      };
      recognition.onend = () => {
        speech.current = null;
        setRecording(false);
      };
      recognition.start();
      speech.current = recognition;
      setRecording(true);
    } catch {
      setError("Голосовой ввод недоступен. Напишите вопрос.");
    }
  }

  return (
    <div className={active ? "flex min-h-0 flex-1 flex-col" : "hidden"}>
      <div
        ref={log}
        role="log"
        aria-label={book ? "Диалог по книге" : "Вопросы ассистенту"}
        className="relative min-h-0 flex-1 space-y-6 overflow-y-auto overscroll-contain bg-slate-50/60 p-4 sm:p-6"
      >
        {!turns.length && !pending && <Welcome mode={mode} book={book} ask={ask} />}
        {turns.map(({ question, reply }, i) => (
          <div key={i} ref={i === turns.length - 1 && !pending ? latest : undefined} className="scroll-mt-4">
            <Question text={question} />
            <Answer mode={mode} reply={reply} />
          </div>
        ))}
        {pending && (
          <div ref={latest} className="scroll-mt-4">
            <Question text={pending} />
            <p className="mt-4 flex items-center gap-2 text-sm text-slate-600" role="status">
              <LoaderCircle size={16} className="motion-safe:animate-spin" />
              {book ? "Ищу в книге…" : "Готовлю ответ…"}
            </p>
          </div>
        )}
      </div>
      <form
        className="shrink-0 border-t border-slate-200 p-3 sm:p-4"
        onSubmit={(event) => {
          event.preventDefault();
          void ask(input);
        }}
      >
        {error && (
          <p className="mb-2 px-1 text-[13px] text-red-700" role="alert">
            {error}
          </p>
        )}
        <div className="flex items-end gap-1 rounded-2xl border border-slate-300 p-1.5 focus-within:border-blue-500 focus-within:ring-2 focus-within:ring-blue-100">
          <textarea
            rows={1}
            enterKeyHint="send"
            maxLength={4000}
            autoComplete="off"
            disabled={!!pending}
            className="min-h-10 max-h-32 min-w-0 flex-1 resize-none field-sizing-content px-2 py-2 text-base leading-6 wrap-anywhere focus-visible:outline-none! sm:text-sm"
            placeholder={book ? "Спросить о стандарте…" : "Задайте вопрос…"}
            aria-label={book ? "Вопрос по Красной книге" : "Вопрос ассистенту"}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                e.preventDefault();
                void ask(input);
              }
            }}
          />
          <button
            type="button"
            disabled={!!pending}
            aria-label={recording ? "Остановить запись" : "Голосовой ввод"}
            onClick={dictate}
            className="grid size-10 place-items-center rounded-xl text-slate-600 hover:bg-slate-100 aria-pressed:bg-red-50 aria-pressed:text-red-700"
            aria-pressed={recording}
          >
            {recording ? <MicOff size={19} /> : <Mic size={19} />}
          </button>
          <button
            className="grid size-10 place-items-center rounded-xl bg-blue-600 text-white hover:bg-blue-700 disabled:bg-slate-200 disabled:text-slate-500"
            disabled={!input.trim() || !!pending || recording}
            aria-label="Отправить"
          >
            <ArrowUp size={21} />
          </button>
        </div>
        <p className={`mt-2 text-center text-xs text-slate-500 ${recording ? "" : "chatHint"}`}>
          {recording
            ? "Слушаю. Проверьте текст перед отправкой."
            : book
              ? "Сверяйте ответ с выдержкой из книги"
              : "Ассистент может ошибаться. Проверяйте ответы."}
        </p>
      </form>
    </div>
  );
}

function Question({ text }: { text: string }) {
  return (
    <p className="ml-auto w-fit max-w-[90%] rounded-2xl rounded-br-md bg-blue-600 px-4 py-3 text-sm leading-relaxed whitespace-pre-wrap text-white wrap-anywhere">
      {text}
    </p>
  );
}
