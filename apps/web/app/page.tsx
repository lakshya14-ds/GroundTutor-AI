import TutorWorkspace from "./tutor-workspace";

export default function Home() {
  return (
    <>
      <a href="#main-content" className="skip-link">Skip to main content</a>
      <header className="workspace-header">
        <div className="workspace-header-inner">
          <span className="brand-icon" aria-hidden="true">G</span>
          <span className="brand-word">GroundTutor</span>
          <span className="header-divider" aria-hidden="true" />
          <span className="text-sm font-normal text-muted-foreground">Study workspace</span>
        </div>
      </header>
      <TutorWorkspace />
    </>
  );
}
