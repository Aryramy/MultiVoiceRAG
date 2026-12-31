"use client";

import { type FormEvent, Fragment, useCallback, useEffect, useId, useRef, useState } from "react";
import { ErrorText, useAction, useText } from "@/components/ui";
import { VoicePanel } from "@/components/voice-panel";
import {
  api,
  ApiError,
  type ChatMessage,
  type Citation,
  type CitationView,
  type Conversation,
  type ConversationWithMessages,
  type Preset,
  reportReasons,
  streamAnswer,
} from "@/lib/api";
import { errorKey } from "@/lib/i18n";
import { byPage } from "@/lib/source-list";
import type { VoiceMessage } from "@/lib/voice-messages";

const direction = (language: string) => (language === "ar" ? "rtl" : "ltr");
const guessLanguage = (text: string) => {
  const arabic = (text.match(/[\u0620-\u064a]/g) ?? []).length;
  const latin = (text.match(/[A-Za-z]/g) ?? []).length;
  return arabic && arabic >= latin ? "ar" : "en";
};
const MARK = /(\[\d+(?:\s*,\s*\d+)*\])/;

type Live = {
  /** Which spoken question this is. The next one can start before this one is loaded. */
  turn?: number;
  question: string;
  language: string;
  /** A follow-up question made complete, when it was. */
  understood?: string;
  sentences: string[];
  ending: string | null;
};

/** Questions and answers. The API decides what may be answered and what may be opened; this
 * only shows it. Each message sets its own direction, as conversations mix languages. */
export function Chat({ id }: { id: string }) {
  const { locale, t } = useText();
  const { error, run } = useAction();
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [active, setActive] = useState<ConversationWithMessages | null>(null);
  const [live, setLive] = useState<Live | null>(null);
  const [question, setQuestion] = useState("");
  const [streamError, setStreamError] = useState<string | null>(null);
  const [voiceOpen, setVoiceOpen] = useState(false);
  const [preset, setPreset] = useState<Preset | null>(null);
  const stopper = useRef<AbortController | null>(null);
  const spoken = useRef<{ turn: number; conversation: string | null }>({
    turn: 0,
    conversation: null,
  });
  const questionId = useId();
  const base = `/workspaces/${id}/chat`;
  const busy = Boolean(live) || voiceOpen;

  const loadList = useCallback(
    async () => setConversations(await api<Conversation[]>("GET", `${base}/conversations`)),
    [base],
  );
  const open = useCallback(
    async (conversationId: string) =>
      setActive(await api<ConversationWithMessages>("GET", `${base}/conversations/${conversationId}`)),
    [base],
  );
  useEffect(() => {
    void run(loadList);
  }, [loadList, run]);
  useEffect(() => {
    // Without it the chat still works, only plainer.
    api<Preset>("GET", `/workspaces/${id}/preset`)
      .then(setPreset)
      .catch(() => undefined);
  }, [id]);
  useEffect(() => () => stopper.current?.abort(), []);

  const ask = async (event: FormEvent) => {
    event.preventDefault();
    const text = question.trim();
    if (!text || busy) return;
    setStreamError(null);
    setQuestion("");
    const controller = new AbortController();
    stopper.current = controller;
    let conversationId = active?.id ?? null;
    setLive({ question: text, language: guessLanguage(text), sentences: [], ending: null });
    try {
      await streamAnswer(
        `${base}/messages`,
        { question: text, conversation_id: conversationId, language: locale },
        (part) => {
          if (part.kind === "conversation") conversationId = part.id;
          else if (part.kind === "started")
            setLive((now) => now && { ...now, language: part.language });
          else if (part.kind === "understood")
            setLive((now) => now && { ...now, understood: part.text });
          else if (part.kind === "sentence")
            setLive((now) => now && { ...now, sentences: [...now.sentences, part.text] });
          else if (part.kind === "refusal" || part.kind === "stopped")
            setLive((now) => now && { ...now, ending: part.text });
        },
        controller.signal,
      );
    } catch (caught) {
      if (caught instanceof ApiError) setStreamError(caught.code);
      else setStreamError("answer_interrupted");
    } finally {
      stopper.current = null;
      // What was sent is saved by the API, so the saved thread replaces the live one.
      await run(async () => {
        if (conversationId) await open(conversationId);
        await loadList();
      });
      setLive(null);
    }
  };

  /** Only what was played is saved, so the saved thread replaces the live one here too. */
  const settle = useCallback(() => {
    const { turn, conversation } = spoken.current;
    void run(async () => {
      if (conversation) await open(conversation);
      await loadList();
    }).then(() => setLive((now) => (now?.turn === turn ? null : now)));
  }, [loadList, open, run]);

  const onVoice = useCallback(
    (message: VoiceMessage) => {
      if (message.type === "heard") {
        const turn = spoken.current.turn + 1;
        spoken.current = { turn, conversation: message.conversation_id };
        const { text } = message;
        setStreamError(null);
        setLive({ turn, question: text, language: guessLanguage(text), sentences: [], ending: null });
      } else if (message.type === "say" && message.number > 0) {
        setLive((now) => now && { ...now, sentences: [...now.sentences, message.text] });
      } else if (message.type === "failed") setStreamError(message.code);
      else if (message.type === "done") settle();
    },
    [settle],
  );

  const onVoiceOpen = useCallback(
    (now: boolean) => {
      setVoiceOpen(now);
      setStreamError(null);
      if (now) spoken.current = { turn: spoken.current.turn, conversation: null };
      // An answer that was still going on when the session ended.
      else settle();
    },
    [settle],
  );

  const remove = (conversation: ConversationWithMessages) => {
    if (!window.confirm(t("confirmDeleteConversation"))) return;
    void run(async () => {
      await api("DELETE", `${base}/conversations/${conversation.id}`);
      setActive(null);
      await loadList();
    });
  };

  return (
    <div className="chat">
      <section aria-labelledby={`${questionId}-list`}>
        <h2 id={`${questionId}-list`}>{t("conversations")}</h2>
        <button
          className="link"
          disabled={busy}
          onClick={() => {
            setActive(null);
            setStreamError(null);
          }}
        >
          {t("newConversation")}
        </button>
        {conversations.length === 0 && <p className="muted">{t("noConversations")}</p>}
        <ul className="list conversations">
          {conversations.map((conversation) => (
            <li key={conversation.id}>
              <button
                className={`link${active?.id === conversation.id ? " active" : ""}`}
                aria-current={active?.id === conversation.id ? "true" : undefined}
                disabled={busy}
                dir="auto"
                onClick={() => void run(() => open(conversation.id))}
              >
                {conversation.title}
              </button>
            </li>
          ))}
        </ul>
      </section>
      <section>
        <h2>{preset?.[`name_${locale}`] || t("chat")}</h2>
        {preset?.[`welcome_${locale}`] && (
          <p className="text">{preset[`welcome_${locale}`]}</p>
        )}
        <p className="muted">{t("chatIntro")}</p>
        {preset?.[`disclaimer_${locale}`] && (
          <p className="disclaimer">{preset[`disclaimer_${locale}`]}</p>
        )}
        {!active && !live && preset && preset[`starters_${locale}`].length > 0 && (
          <ul className="starters" aria-label={t("starters")}>
            {preset[`starters_${locale}`].map((starter, index) => (
              <li key={index}>
                <button
                  type="button"
                  className="quiet"
                  disabled={busy}
                  onClick={() => {
                    // Only fills the box, so a click never spends a question.
                    setQuestion(starter);
                    document.getElementById(questionId)?.focus();
                  }}
                >
                  {starter}
                </button>
              </li>
            ))}
          </ul>
        )}
        <ErrorText code={error} />
        {active?.messages.map((message) => (
          <Message key={message.id} message={message} workspaceId={id} />
        ))}
        {live && (
          <div aria-live="polite">
            <article className="message user">
              <p className="who muted">{t("youAsked")}</p>
              <p className="text" lang={live.language} dir={direction(live.language)}>
                {live.question}
              </p>
            </article>
            <article className="message assistant">
              <p className="who muted">{t("answer")}</p>
              <UnderstoodAs text={live.understood} />
              <p className="text" lang={live.language} dir={direction(live.language)}>
                <MarkedText text={live.sentences.join(" ")} />
                {live.ending && `${live.sentences.length ? "\n\n" : ""}${live.ending}`}
              </p>
              {!live.ending && <p className="muted">{t("answering")}</p>}
            </article>
          </div>
        )}
        {streamError && (
          <p role="alert" className="error">
            {streamError === "answer_interrupted" ? t("answerInterrupted") : t(errorKey(streamError))}
          </p>
        )}
        <VoicePanel
          workspaceId={id}
          conversationId={active?.id ?? null}
          disabled={Boolean(live)}
          onMessage={onVoice}
          onOpenChange={onVoiceOpen}
        />
        <form className="ask" onSubmit={ask}>
          <div className="field">
            <label htmlFor={questionId}>{t("question")}</label>
            <textarea
              id={questionId}
              dir="auto"
              required
              maxLength={2000}
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter" && !event.shiftKey) {
                  event.preventDefault();
                  event.currentTarget.form?.requestSubmit();
                }
              }}
            />
          </div>
          {live && !voiceOpen ? (
            <button type="button" onClick={() => stopper.current?.abort()}>
              {t("stopAnswer")}
            </button>
          ) : (
            <button disabled={voiceOpen}>{t("ask")}</button>
          )}
        </form>
        {active && !busy && (
          <p>
            <button className="link danger" onClick={() => remove(active)}>
              {t("deleteConversation")}
            </button>
          </p>
        )}
      </section>
    </div>
  );
}

/** What a follow-up question was taken to mean, so that a wrong guess can be seen. */
export function UnderstoodAs({ text }: { text?: string | null }) {
  const { t } = useText();
  if (!text) return null;
  return (
    <p className="muted">
      {t("understoodAs")}{" "}
      <bdi lang={guessLanguage(text)}>{text}</bdi>
    </p>
  );
}

function MarkedText({
  text,
  onMarker,
}: {
  text: string;
  onMarker?: (marker: number) => void;
}) {
  return text.split(MARK).map((part, index) => {
    if (!MARK.test(part)) return <span key={index}>{part}</span>;
    const numbers = part.slice(1, -1).split(",").map((n) => Number(n.trim()));
    return (
      <span key={index}>
        {numbers.map((number) =>
          onMarker ? (
            <button
              key={number}
              type="button"
              className="marker"
              aria-label={`[${number}]`}
              onClick={() => onMarker(number)}
            >
              <bdi>[{number}]</bdi>
            </button>
          ) : (
            <sup key={number} className="marker">
              <bdi>[{number}]</bdi>
            </sup>
          ),
        )}
      </span>
    );
  });
}

function Message({ message, workspaceId }: { message: ChatMessage; workspaceId: string }) {
  const { t } = useText();
  const { error, run } = useAction();
  const [shown, setShown] = useState<CitationView | null>(null);
  const [reported, setReported] = useState(message.reported);
  const base = `/workspaces/${workspaceId}/chat`;
  const mine = message.role === "user";
  const byMarker = new Map(message.citations.map((c) => [c.marker, c]));
  const show = (citation: Citation | undefined) => {
    if (!citation?.id) return;
    void run(async () =>
      setShown(await api<CitationView>("GET", `${base}/citations/${citation.id}`)),
    );
  };

  return (
    <article className={`message ${message.role}${message.refusal ? " refused" : ""}`}>
      <p className="who muted">{mine ? t("youAsked") : t("answer")}</p>
      <UnderstoodAs text={message.understood_as} />
      {/* Only the message itself takes its language's direction; the rest is the page's. */}
      <p className="text" lang={message.language} dir={direction(message.language)}>
        <MarkedText text={message.text} onMarker={(n) => show(byMarker.get(n))} />
      </p>
      {message.interrupted && <p className="muted">{t("spokenAnswerCut")}</p>}
      {message.citations.length > 0 && (
        <>
          <p className="who muted">{t("sources")}</p>
          <ul className="sources">
            {byPage(message.citations).map(({ first: citation, citations }) => (
              <li key={citation.marker}>
                {citation.available ? (
                  <>
                    <bdi>{citation.title}</bdi>,{" "}
                    {citation.sheet ? (
                      <>
                        {t("sourceSheet")} <bdi>{citation.sheet}</bdi>
                      </>
                    ) : citation.page_start === citation.page_end ? (
                      t("sourcePage", { page: String(citation.page_start) })
                    ) : (
                      t("sourcePages", {
                        start: String(citation.page_start),
                        end: String(citation.page_end),
                      })
                    )}
                    <span className="actions">
                      {citations.length === 1 ? (
                        <button className="link" onClick={() => show(citation)}>
                          {t("openSource")} <bdi>[{citation.marker}]</bdi>
                        </button>
                      ) : (
                        <span>
                          {t("openSources")}{" "}
                          {citations.map((one) => (
                            <Fragment key={one.marker}>
                              <button
                                className="link"
                                aria-label={`${t("openSource")} [${one.marker}]`}
                                onClick={() => show(one)}
                              >
                                <bdi>[{one.marker}]</bdi>
                              </button>{" "}
                            </Fragment>
                          ))}
                        </span>
                      )}
                      <a
                        href={`/api/workspaces/${workspaceId}/documents/${citation.document_id}/file`}
                      >
                        {t("downloadSource")}
                      </a>
                    </span>
                  </>
                ) : (
                  <span className="muted">{t("sourceRemoved")}</span>
                )}
              </li>
            ))}
          </ul>
        </>
      )}
      <ErrorText code={error} />
      {shown && (
        <div role="region" aria-label={t("citedPassage")}>
          <p>
            <strong>
              <bdi>{shown.title}</bdi>
            </strong>
          </p>
          {!shown.current && <p className="muted">{t("sourceOutdated")}</p>}
          <p className="passage" dir="auto">
            {shown.passage}
          </p>
          <button className="link" onClick={() => setShown(null)}>
            {t("closeSource")}
          </button>
        </div>
      )}
      {!mine &&
        (reported ? (
          <p role="status" className="muted">
            {t("reported")}
          </p>
        ) : (
          <Report base={base} messageId={message.id} onDone={() => setReported(true)} />
        ))}
    </article>
  );
}

function Report({
  base,
  messageId,
  onDone,
}: {
  base: string;
  messageId: string;
  onDone: () => void;
}) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const reasonId = useId();
  const noteId = useId();
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const note = String(form.get("note") ?? "").trim();
    void run(async () => {
      await api("POST", `${base}/messages/${messageId}/report`, {
        reason: form.get("reason"),
        note: note || null,
      });
      onDone();
    });
  };
  return (
    <details>
      <summary>{t("reportAnswer")}</summary>
      <form onSubmit={submit}>
        <div className="field">
          <label htmlFor={reasonId}>{t("reportWhy")}</label>
          <select id={reasonId} name="reason" defaultValue="wrong">
            {reportReasons.map((reason) => (
              <option key={reason} value={reason}>
                {t(`reportReason_${reason}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor={noteId}>{t("reportNote")}</label>
          <textarea id={noteId} name="note" dir="auto" maxLength={500} />
        </div>
        <ErrorText code={error} />
        <button disabled={busy}>{t("sendReport")}</button>
      </form>
    </details>
  );
}
