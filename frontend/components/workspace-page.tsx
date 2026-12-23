"use client";

import Link from "next/link";
import { useParams } from "next/navigation";
import { type ReactNode, useEffect, useState } from "react";
import { SignedInPage } from "@/components/session";
import { ErrorText, useText } from "@/components/ui";
import { api, ApiError, type Role } from "@/lib/api";
import type { Key } from "@/lib/i18n";

export type Workspace = { id: string; name: string; role: Role };

/** The admin's pages of a workspace, in menu order. The address is the last part of the path. */
export const adminPages = [
  ["documents", "documents"],
  ["settings", "settings"],
  ["people", "people"],
  ["assistant", "assistant"],
  ["usage", "usage"],
  ["reports", "reports"],
  ["audit", "audit"],
] as const satisfies readonly (readonly [string, Key])[];

/** Signs in, loads the workspace and shows its name and menu. Hiding a page here is only a
 * convenience: the API refuses everyone but admins, whatever this shows. */
export function WorkspacePage({
  current,
  adminOnly = false,
  children,
}: {
  current: string | null;
  adminOnly?: boolean;
  children?: (workspace: Workspace) => ReactNode;
}) {
  const { id } = useParams<{ id: string }>();
  return (
    <SignedInPage>
      {() => (
        <View key={id} id={id} current={current} adminOnly={adminOnly}>
          {children}
        </View>
      )}
    </SignedInPage>
  );
}

function View({
  id,
  current,
  adminOnly,
  children,
}: {
  id: string;
  current: string | null;
  adminOnly: boolean;
  children?: (workspace: Workspace) => ReactNode;
}) {
  const { locale, t } = useText();
  const [workspace, setWorkspace] = useState<Workspace | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Workspace>("GET", `/workspaces/${encodeURIComponent(id)}`)
      .then(setWorkspace)
      .catch((caught) => setError(caught instanceof ApiError ? caught.code : "unknown"));
  }, [id]);
  if (!workspace) return error ? <ErrorText code={error} /> : <p>{t("loading")}</p>;
  const admin = workspace.role === "admin";
  const pages: (readonly [string, Key])[] = [["chat", "openChat"], ...(admin ? adminPages : [])];
  return (
    <>
      <section>
        <h1>
          <bdi>{workspace.name}</bdi>
        </h1>
        <p className="muted">{t("yourRole", { role: t(`role_${workspace.role}`) })}</p>
        <nav aria-label={t("workspaceMenu")}>
          {pages.map(([path, label]) => (
            <Link
              key={path}
              href={`/${locale}/workspaces/${workspace.id}/${path}`}
              aria-current={current === path ? "page" : undefined}
            >
              {t(label)}
            </Link>
          ))}
        </nav>
      </section>
      {adminOnly && !admin ? <p>{t("adminsOnly")}</p> : children?.(workspace)}
    </>
  );
}
