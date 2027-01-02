interface NoResultNoticeProps {
  title: string;
  reason: string;
}

// The button that starts a job is at the bottom of its page, and this notice is at the top.
const scrollToNotice = (notice: HTMLElement | null) =>
  notice?.scrollIntoView?.({ block: 'center' });

export function NoResultNotice({ title, reason }: NoResultNoticeProps) {
  return (
    <div
      ref={scrollToNotice}
      role="alert"
      className="p-4 bg-red-500/10 border border-red-500/30 rounded text-red-400 text-sm font-theme-data"
    >
      <span className="font-bold">{title}</span> {reason}
    </div>
  );
}
