interface ScanProgressViewProps {
  repoPath: string;
}

export function ScanProgressView({ repoPath }: ScanProgressViewProps) {
  return (
    <div
      role="status"
      className="bg-[var(--surface)] border border-[var(--border)] rounded p-6 space-y-4"
    >
      <h3 className="text-lg font-theme-data text-[var(--acid-green)] animate-pulse">Scanning...</h3>
      <p className="text-sm text-[var(--text-muted)] break-words">
        Repository: <span className="text-[var(--acid-cyan)]">{repoPath}</span>
      </p>
      <p className="text-sm text-[var(--text-muted)]">
        The server doesn&apos;t report how far it is. The result appears here when the scan has
        finished.
      </p>
    </div>
  );
}

export default ScanProgressView;
