import Link from 'next/link';

/** Used as the layout of a hidden tool. It leaves out the page below it, so none of that page renders. */
export default function ToolNotAvailable() {
  return (
    <main className="min-h-[60vh] flex items-center justify-center p-4">
      <div className="max-w-md w-full border border-border bg-surface p-6 font-theme-data text-center">
        <h1 className="text-lg font-bold text-[var(--accent)] mb-3">Not available yet</h1>
        <p className="text-sm text-text mb-2">Security scan, code review, codebase audit and document audits</p>
        <p className="text-sm text-text-muted mb-6">These tools don&apos;t return results yet.</p>
        <Link
          href="/hub"
          className="inline-block border border-[var(--accent)] text-[var(--accent)] py-2 px-4 text-sm hover:bg-[var(--accent)] hover:text-bg transition-colors"
        >
          See what you can do now
        </Link>
      </div>
    </main>
  );
}
