/**
 * React + TypeScript entry point.
 * Frontend HTML/JS/CSS lama tetap utuh di public/legacy dan dimuat di iframe.
 * Ini menjaga seluruh alur fitur dan kontrak API lama selama migrasi kompatibilitas.
 */
export default function App() {
  return (
    <main className="app-shell">
      <iframe
        className="legacy-app"
        title="V-TEKI AI Customer Support Workspace"
        src="/legacy/index.html"
        allow="clipboard-read; clipboard-write"
      />
    </main>
  );
}
