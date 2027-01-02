/** Tools that don't return results yet. Their pages show a notice, and nothing may link to them. */
export const HIDDEN_TOOLS = ['/security-scan', '/code-review', '/codebase-audit', '/audit'];

export function isHiddenTool(href: string | undefined): boolean {
  const path = href?.split(/[?#]/)[0];
  return HIDDEN_TOOLS.some(tool => path === tool || path?.startsWith(`${tool}/`));
}
