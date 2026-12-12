import { Alert, AlertDescription } from "@/components/ui/alert";

export default function ErrorNotice({ error }: { error: Error | null }) {
  if (!error) return null;
  return <Alert variant="destructive"><AlertDescription>{error.message}</AlertDescription></Alert>;
}
