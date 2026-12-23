"use client";

import { Documents } from "@/components/documents";
import { OcrSettings } from "@/components/ocr-settings";
import { WorkspacePage } from "@/components/workspace-page";

export default function DocumentsPage() {
  return (
    <WorkspacePage current="documents" adminOnly>
      {(workspace) => (
        <>
          <Documents id={workspace.id} />
          <OcrSettings id={workspace.id} />
        </>
      )}
    </WorkspacePage>
  );
}
