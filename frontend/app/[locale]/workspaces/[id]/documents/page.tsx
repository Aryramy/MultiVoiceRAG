"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { useEffect, useState } from "react";
import { Documents } from "@/components/documents";
import { OcrSettings } from "@/components/ocr-settings";
import { SignedInPage } from "@/components/session";
import { ErrorText, useText } from "@/components/ui";
import { api, ApiError, type Role } from "@/lib/api";

type Workspace = { id: string; name: string; role: Role };

export default function DocumentsPage() {
  const { id } = useParams<{ id: string }>();
  return <SignedInPage>{() => <DocumentsView key={id} id={id} />}</SignedInPage>;
}

function DocumentsView({ id }: { id: string }) {
  const { locale, t } = useText();
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Workspace>("GET", `/workspaces/${encodeURIComponent(id)}`)
      .then(setWorkspace)
      .catch((caught) => setError(caught instanceof ApiError ? caught.code : "unknown"));
  }, [id]);
  if (!workspace) return error ? <ErrorText code={error} /> : <p>{t("loading")}</p>;
  return (
    <>
      <section>
        <p>
          <Link href={`/${locale}/workspaces/${id}`}>{t("backToWorkspace")}</Link>
        </p>
        <h1>
          {t("documents")} · <bdi>{workspace.name}</bdi>
        </h1>
        {/* Only a convenience: the API refuses everyone but admins, whatever this page shows. */}
        {workspace.role !== "admin" && <p>{t("documentsAdminsOnly")}</p>}
      </section>
      {workspace.role === "admin" && (
        <>
          <Documents id={workspace.id} />
          <OcrSettings id={workspace.id} />
        </>
      )}
    </>
  );
}
