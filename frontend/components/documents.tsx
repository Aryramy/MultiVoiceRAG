"use client";

import { type FormEvent, useCallback, useEffect, useMemo, useState } from "react";
import { ErrorText, useAction, useText } from "@/components/ui";
import {
  api,
  ApiError,
  type Deletion,
  type DocumentVersion,
  type OcrEstimate,
  type Reservation,
  uploadFile,
  type Visibility,
  visibilities,
} from "@/lib/api";
import { reasonKey } from "@/lib/i18n";

// The same lists as the API's, so the screen only offers what it will accept. The API decides.
const IN_PROGRESS = ["awaiting_upload", "receiving", "queued", "processing", "awaiting_ocr"];
const HAS_FILE = ["queued", "processing", "awaiting_ocr", "failed", "searchable", "superseded"];
const WORKING = ["receiving", "queued", "processing"];

export function Documents({ id }: { id: string }) {
  const { t } = useText();
  const { error, run } = useAction();
  const [rows, setRows] = useState<DocumentVersion[]>([]);
  const [deletions, setDeletions] = useState<Deletion[]>([]);
  const [loaded, setLoaded] = useState(false);
  const base = `/workspaces/${id}/documents`;

  const load = useCallback(async () => {
    const [list, pending] = await Promise.all([
      api<DocumentVersion[]>("GET", base),
      api<Deletion[]>("GET", `${base}/deletions`),
    ]);
    setRows(list);
    setDeletions(pending);
    setLoaded(true);
  }, [base]);
  useEffect(() => {
    void run(load);
  }, [load, run]);

  // Progress is real, so ask again while anything is being received or processed or removed.
  // An approved version still says "waiting for OCR" until the worker picks it up.
  const active =
    rows.some((row) => WORKING.includes(row.state) || row.ocr_approved) || deletions.length > 0;
  useEffect(() => {
    if (!active) return;
    const timer = setInterval(() => void load().catch(() => undefined), 3000);
    return () => clearInterval(timer);
  }, [active, load]);

  const documents = useMemo(() => {
    const byDocument = new Map<string, DocumentVersion[]>();
    for (const row of rows) byDocument.set(row.id, [...(byDocument.get(row.id) ?? []), row]);
    return [...byDocument.values()];
  }, [rows]);

  return (
    <>
      <section>
        <h2>{t("uploadTitle")}</h2>
        <p className="muted">{t("documentsText")}</p>
        <FilePicker
          id={id}
          reservePath={base}
          withVisibility
          label={t("upload")}
          onDone={load}
        />
      </section>
      <section>
        <h2>{t("documents")}</h2>
        <ErrorText code={error} />
        {loaded && documents.length === 0 && <p className="muted">{t("noDocuments")}</p>}
        <ul className="list documents">
          {documents.map((versions) => (
            <DocumentItem key={versions[0].id} id={id} versions={versions} reload={load} />
          ))}
        </ul>
      </section>
      {deletions.length > 0 && (
        <section>
          <h2>{t("deletions")}</h2>
          <p className="muted">{t("deletionsText")}</p>
          <ul className="list">
            {deletions.map((entry) => (
              <li key={`${entry.target_type}-${entry.target_id}`}>
                <span>
                  {entry.target_type === "document" ? t("deletion_document") : t("deletion_version")}
                  {" · "}
                  <span className="muted">{t("deletionTries", { count: String(entry.attempts) })}</span>
                </span>
                <span className={entry.stuck ? "error" : "muted"}>
                  {entry.stuck ? t("deletionStuck") : t("deletionWorking")}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

/** Reserves an upload, then streams the file. The server checks the patient-data confirmation. */
function FilePicker({
  id,
  reservePath,
  withVisibility,
  label,
  onDone,
}: {
  id: string;
  reservePath: string;
  withVisibility?: boolean;
  label: string;
  onDone: () => Promise<void>;
}) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [visibility, setVisibility] = useState<Visibility>("internal");
  const [confirmed, setConfirmed] = useState(false);
  const [status, setStatus] = useState<string | null>(null);

  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const file = new FormData(form).get("file");
    if (!(file instanceof File) || file.size === 0) return;
    void run(async () => {
      setStatus(null);
      const body = {
        file_name: file.name,
        no_patient_data: confirmed,
        ...(withVisibility ? { visibility } : {}),
      };
      const reservation = await api<Reservation>("POST", reservePath, body);
      if (file.size > reservation.max_bytes) throw new ApiError(413, "file_too_large");
      try {
        await uploadFile(
          `/workspaces/${id}/documents/${reservation.document_id}/versions/${reservation.version_id}/file`,
          file,
          (sent, total) =>
            setStatus(
              sent < total
                ? t("uploading", { percent: String(Math.floor((sent / total) * 100)) })
                : t("checkingFile"),
            ),
        );
        setStatus(t("uploaded"));
        form.reset();
        setConfirmed(false);
      } finally {
        // A rejected file still leaves a row that explains why.
        await onDone();
      }
    });
  };

  return (
    <form onSubmit={submit}>
      <div className="field">
        <label htmlFor={`${reservePath}-file`}>{t("file")}</label>
        <input
          id={`${reservePath}-file`}
          name="file"
          type="file"
          accept=".pdf,.docx,.xlsx,.csv,.txt,.md"
          required
          dir="auto"
        />
      </div>
      {withVisibility && (
        <div className="field">
          <label htmlFor="upload-visibility">{t("visibility")}</label>
          <select
            id="upload-visibility"
            value={visibility}
            onChange={(event) => setVisibility(event.target.value as Visibility)}
          >
            {visibilities.map((value) => (
              <option key={value} value={value}>
                {t(`visibility_${value}`)}
              </option>
            ))}
          </select>
        </div>
      )}
      <label className="check">
        <input
          type="checkbox"
          required
          checked={confirmed}
          onChange={(event) => setConfirmed(event.target.checked)}
        />
        {t("patientDataConfirm")}
      </label>
      <ErrorText code={error} />
      <p role="status" className="muted">
        {status}
      </p>
      <button disabled={busy}>{label}</button>
    </form>
  );
}

function DocumentItem({
  id,
  versions,
  reload,
}: {
  id: string;
  versions: DocumentVersion[];
  reload: () => Promise<void>;
}) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const first = versions[0];
  const replacing = versions.some((version) => IN_PROGRESS.includes(version.state));
  const base = `/workspaces/${id}/documents/${first.id}`;
  return (
    <li className="document">
      <div className="row">
        <h3>
          <bdi>{first.title}</bdi>{" "}
          <small>{t(`visibility_${first.visibility}`)}</small>
        </h3>
        <button
          className="link danger"
          disabled={busy}
          onClick={() => {
            if (window.confirm(t("confirmDeleteDocument", { title: first.title }))) {
              void run(async () => {
                await api("DELETE", base);
                await reload();
              });
            }
          }}
        >
          {t("deleteDocument")}
        </button>
      </div>
      <ErrorText code={error} />
      {versions.map((version) => (
        <VersionRow key={version.version_id} id={id} version={version} reload={reload} />
      ))}
      <details>
        <summary>{t("replace")}</summary>
        <p className="muted">{replacing ? t("replaceBusy") : t("replaceText")}</p>
        {!replacing && (
          <FilePicker id={id} reservePath={`${base}/versions`} label={t("replace")} onDone={reload} />
        )}
      </details>
    </li>
  );
}

function VersionRow({
  id,
  version,
  reload,
}: {
  id: string;
  version: DocumentVersion;
  reload: () => Promise<void>;
}) {
  const { locale, t } = useText();
  const { busy, error, run } = useAction();
  const total = version.page_count ?? 0;
  const reading = version.state === "queued" || version.state === "processing";
  const base = `/workspaces/${id}/documents/${version.id}`;
  return (
    <div className="version">
      <div className="row">
        <span>
          <strong>{t(`state_${version.state}`)}</strong>{" "}
          <span className="muted">
            {t("versionUploaded", {
              date: new Date(version.created_at).toLocaleDateString(locale),
            })}
            {version.page_count !== null && ` · ${t("pageCount", { count: String(version.page_count) })}`}
            {version.size_bytes !== null &&
              ` · ${
                version.size_bytes < 1048576
                  ? t("fileSizeKb", { size: String(Math.max(1, Math.round(version.size_bytes / 1024))) })
                  : t("fileSize", { size: (version.size_bytes / 1048576).toFixed(1) })
              }`}
          </span>
        </span>
        <span className="actions">
          {HAS_FILE.includes(version.state) && (
            <a href={`/api${base}/file?version_id=${version.version_id}`}>{t("download")}</a>
          )}
          {version.state !== "searchable" && (
            <button
              className="link danger"
              disabled={busy}
              onClick={() => {
                if (window.confirm(t("confirmDeleteVersion"))) {
                  void run(async () => {
                    await api("DELETE", `${base}/versions/${version.version_id}`);
                    await reload();
                  });
                }
              }}
            >
              {t("deleteVersion")}
            </button>
          )}
        </span>
      </div>
      {reading && total > 0 && (
        <p>
          <progress value={version.pages_read} max={total} aria-label={t("state_processing")} />{" "}
          {version.ocr_waiting > 0 && version.pages_read >= total
            ? t("ocrLeft", { count: String(version.ocr_waiting) })
            : t("pagesRead", { done: String(version.pages_read), total: String(total) })}
        </p>
      )}
      {version.state === "awaiting_ocr" && version.ocr_approved && (
        <p role="status">{t("ocrQueued", { count: String(version.ocr_waiting) })}</p>
      )}
      {version.error && version.state !== "searchable" && (
        <p className={version.state === "awaiting_ocr" ? "muted" : "error"}>
          {t("reasonLabel", { reason: t(reasonKey(version.error)) })}
        </p>
      )}
      <ErrorText code={error} />
      {version.state === "awaiting_ocr" && !version.ocr_approved && (
        <OcrPanel id={id} version={version} reload={reload} />
      )}
      {version.ocr_low > 0 && <LowConfidence id={id} version={version} />}
    </div>
  );
}

function OcrPanel({
  id,
  version,
  reload,
}: {
  id: string;
  version: DocumentVersion;
  reload: () => Promise<void>;
}) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [estimate, setEstimate] = useState<OcrEstimate | null>(null);
  const [approved, setApproved] = useState(false);
  const base = `/workspaces/${id}/documents/${version.id}/versions/${version.version_id}/ocr`;
  const refresh = useCallback(async () => setEstimate(await api<OcrEstimate>("GET", base)), [base]);
  useEffect(() => {
    void run(refresh);
  }, [refresh, run]);

  const act = (action: () => Promise<void>) =>
    run(async () => {
      try {
        await action();
      } catch (caught) {
        // The page count moved: show the new estimate, then report why.
        if (caught instanceof ApiError && caught.code === "estimate_changed") await refresh();
        throw caught;
      }
      await reload();
    });

  return (
    <div className="ocr">
      <h4>{t("ocrTitle")}</h4>
      {estimate && (
        <>
          <ul>
            <li>{t("ocrNeeded", { count: String(estimate.pages) })}</li>
            <li>{t("ocrCached", { count: String(estimate.cached) })}</li>
            <li>
              {t("ocrCost", {
                count: String(estimate.to_bill),
                left: String(estimate.month_left),
                cap: String(estimate.month_cap),
              })}
            </li>
            <li>
              {estimate.model && estimate.provider
                ? t("ocrUses", { provider: t(`provider_${estimate.provider}`), model: estimate.model })
                : t("ocrNone")}
            </li>
          </ul>
          {estimate.low_confidence_pages.length > 0 && (
            <p>
              {t("lowPageList", { pages: estimate.low_confidence_pages.join(", ") })}
            </p>
          )}
          {estimate.blocked && <ErrorText code={estimate.blocked} />}
        </>
      )}
      <ErrorText code={error} />
      <p role="status">{approved && t("ocrApproved")}</p>
      <div className="actions">
        <button
          disabled={busy || !estimate || estimate.blocked !== null}
          onClick={() =>
            estimate &&
            act(async () => {
              await api("POST", `${base}/approve`, { expected_pages: estimate.to_bill });
              setApproved(true);
            })
          }
        >
          {t("approveOcr", { count: String(estimate?.to_bill ?? 0) })}
        </button>
        <button
          className="link"
          disabled={busy}
          onClick={() => {
            if (window.confirm(t("confirmSkipOcr"))) {
              void act(() => api("POST", `${base}/skip`));
            }
          }}
        >
          {t("skipOcr")}
        </button>
        <button className="link" disabled={busy} onClick={() => run(refresh)}>
          {t("refresh")}
        </button>
      </div>
    </div>
  );
}

/** Pages OCR read with low confidence. The model's own confidence is not trusted on its own, so
 * the admin is always pointed at these pages. */
function LowConfidence({ id, version }: { id: string; version: DocumentVersion }) {
  const { t } = useText();
  const { busy, error, run } = useAction();
  const [pages, setPages] = useState<number[] | null>(null);
  return (
    <div>
      <p>{t("lowConfidence", { count: String(version.ocr_low) })}</p>
      {pages ? (
        <p>{t("lowPageList", { pages: pages.join(", ") })}</p>
      ) : (
        <button
          className="link"
          disabled={busy}
          onClick={() =>
            run(async () => {
              const found = await api<OcrEstimate>(
                "GET",
                `/workspaces/${id}/documents/${version.id}/versions/${version.version_id}/ocr`,
              );
              setPages(found.low_confidence_pages);
            })
          }
        >
          {t("showPages")}
        </button>
      )}
      <ErrorText code={error} />
    </div>
  );
}
