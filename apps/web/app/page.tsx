import { BooksMark } from "@/components/ui/books-brand";
import TutorWorkspace from "./tutor-workspace";

export default function Home() {
  return (
    <>
      <a href="#main-content" className="skip-link">Skip to main content</a>
      <header className="workspace-header">
        <div className="workspace-header-inner">
          <div className="brand-group">
            <BooksMark size="sm" />
            <span className="brand-word">GroundTutor</span>
            <span className="header-divider" aria-hidden="true" />
            <span className="hidden text-sm font-normal text-muted-foreground sm:inline">Study workspace</span>
          </div>
          <span className="hidden rounded-full bg-surface-lavender px-3 py-1 text-xs font-medium text-accent sm:inline-flex">
            Source-grounded
          </span>
        </div>
      </header>
      <TutorWorkspace />
    </>
  );
}
