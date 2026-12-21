"use client";

import Link from "next/link";
import { useParams, usePathname } from "next/navigation";
import { type FormEvent, type ReactNode, useCallback, useId, useState } from "react";
import { ApiError } from "@/lib/api";
import { errorKey, isLocale, type Key, type Locale, translate } from "@/lib/i18n";

export function useText() {
  const params = useParams<{ locale: string }>();
  const locale: Locale = isLocale(params.locale) ? params.locale : "en";
  const t = useCallback(
    (key: Key, values?: Record<string, string>) => translate(locale, key, values),
    [locale],
  );
  return { locale, t };
}

/** Runs an action, showing its error and blocking a second click until it ends. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const run = useCallback(async (action: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError(caught instanceof ApiError ? caught.code : "unknown");
    } finally {
      setBusy(false);
    }
  }, []);
  return { busy, error, run };
}

export function ErrorText({ code }: { code: string | null }) {
  const { t } = useText();
  return (
    <p role="alert" className="error">
      {code ? t(errorKey(code)) : ""}
    </p>
  );
}

export function Header({ children }: { children?: ReactNode }) {
  const { locale, t } = useText();
  const pathname = usePathname();
  const other = locale === "ar" ? "en" : "ar";
  const target = pathname.replace(/^\/[^/]+/, `/${other}`);
  return (
    <header>
      <Link href={`/${locale}`} className="brand">
        {t("appName")}
      </Link>
      <nav>
        {children}
        <a
          href={target}
          lang={other}
          onClick={(event) => {
            // Keep the one-time token of an invitation or reset link.
            event.preventDefault();
            window.location.assign(target + window.location.hash);
          }}
        >
          {t("otherLanguage")}
        </a>
      </nav>
    </header>
  );
}

export function Card({ title, children }: { title: string; children: ReactNode }) {
  return (
    <>
      <Header />
      <main className="narrow">
        <section>
          <h1>{title}</h1>
          {children}
        </section>
      </main>
    </>
  );
}

type FieldProps = {
  name: string;
  label: string;
  type?: string;
  hint?: string;
  autoComplete?: string;
  minLength?: number;
  maxLength?: number;
  min?: number;
  max?: number;
  step?: number;
  defaultValue?: string | number;
  code?: boolean;
};

export function Field({ label, hint, code, ...input }: FieldProps) {
  const id = useId();
  // Emails, passwords and codes read left to right, even on an Arabic page.
  const ltr = code || input.type === "email" || input.type === "password";
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        required
        dir={ltr ? "ltr" : "auto"}
        aria-describedby={hint ? `${id}-hint` : undefined}
        {...input}
      />
      {hint && (
        <small id={`${id}-hint`}>
          {hint}
        </small>
      )}
    </div>
  );
}

/** Calls `onSubmit` with the form's text values. */
export function Form({
  onSubmit,
  action,
  children,
}: {
  onSubmit: (values: Record<string, string>, form: HTMLFormElement) => Promise<void>;
  action: string;
  children?: ReactNode;
}) {
  const { busy, error, run } = useAction();
  const submit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = event.currentTarget;
    const values: Record<string, string> = {};
    new FormData(form).forEach((value, key) => {
      values[key] = String(value);
    });
    void run(() => onSubmit(values, form));
  };
  return (
    <form onSubmit={submit} method="post">
      {children}
      <ErrorText code={error} />
      <button disabled={busy}>{action}</button>
    </form>
  );
}
