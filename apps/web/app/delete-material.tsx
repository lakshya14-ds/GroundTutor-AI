"use client";

import { useState } from "react";
import { AlertDialog } from "radix-ui";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { IconTrash } from "@/components/ui/icons";
import ErrorNotice from "./error-notice";
import type { StudyDocument, TutorApi } from "./tutor-api";

export default function DeleteMaterial({ api, document, onDeleted, onReconnect }: {
  api: TutorApi;
  document: StudyDocument;
  onDeleted: (documentId: string) => Promise<void>;
  onReconnect?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const removal = useMutation({
    mutationFn: () => api.deleteDocument(document.id),
    onSuccess: async () => {
      setOpen(false);
      await onDeleted(document.id);
    },
  });
  return (
    <AlertDialog.Root open={open} onOpenChange={(next) => {
      if (!removal.isPending) {
        if (next) removal.reset();
        setOpen(next);
      }
    }}>
      <AlertDialog.Trigger asChild>
        <Button variant="outline" size="sm">
          <IconTrash />
          <span>Delete material</span>
        </Button>
      </AlertDialog.Trigger>
      <AlertDialog.Portal>
        <AlertDialog.Overlay className="alert-dialog-overlay fixed inset-0 z-40 bg-[#14131a]/45 backdrop-blur-[2px]" />
        <AlertDialog.Content className="alert-dialog-content fixed top-1/2 left-1/2 z-50 flex max-h-[90dvh] w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 flex-col gap-4 overflow-auto rounded-3xl border border-border bg-card p-6 shadow-[0_24px_54px_-24px_rgba(20,19,26,0.35)]">
          <AlertDialog.Title className="font-display text-lg font-semibold text-foreground">Delete this material?</AlertDialog.Title>
          <AlertDialog.Description className="text-sm text-muted-foreground wrap-anywhere">
            Permanently delete “{document.title}” and its files, topics, questions, attempts, and mastery.
          </AlertDialog.Description>
          <ErrorNotice error={removal.error} onReconnect={onReconnect} />
          <div className="flex flex-wrap justify-end gap-2">
            <AlertDialog.Cancel asChild><Button variant="outline" disabled={removal.isPending}>Cancel</Button></AlertDialog.Cancel>
            <Button variant="destructive" disabled={removal.isPending} onClick={() => removal.mutate()}>
              {removal.isPending ? "Deleting…" : "Delete permanently"}
            </Button>
          </div>
        </AlertDialog.Content>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  );
}
