import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";

import { ApiError } from "./tutor-api";

export default function ErrorNotice({
  error,
  onReconnect,
}: {
  error: Error | null;
  onReconnect?: () => void;
}) {
  if (!error) return null;
  const expired = error instanceof ApiError && error.code === "session_expired";
  return (
    <Alert variant="destructive">
      <AlertDescription className="flex flex-col items-start gap-2">
        <span>{error.message}</span>
        {expired && onReconnect && (
          <Button type="button" size="sm" variant="outline" onClick={onReconnect}>
            Start new session
          </Button>
        )}
      </AlertDescription>
    </Alert>
  );
}
