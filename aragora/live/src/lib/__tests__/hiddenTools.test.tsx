import { existsSync, readdirSync, readFileSync } from 'fs';
import { join, relative } from 'path';
import { render, screen } from '@testing-library/react';
import { Breadcrumbs } from '@/components/ui/Breadcrumbs';
import { useCommandPaletteStore } from '@/store/commandPaletteStore';
import { HIDDEN_TOOLS, isHiddenTool } from '../hiddenTools';

let pathname = '/';
jest.mock('next/navigation', () => ({ usePathname: () => pathname }));

const SRC = join(__dirname, '../..');
const PAGES = join(SRC, 'app/(app)');

/** A quoted address of a hidden tool, such as '/audit' or `/audit/new?documents=…`. */
const LINK = new RegExp(`["'\`](${HIDDEN_TOOLS.join('|')})(?=["'\`/?#$])`);

function sourceFiles(folder: string): string[] {
  return readdirSync(folder, { withFileTypes: true }).flatMap(entry => {
    const path = join(folder, entry.name);
    if (entry.isDirectory()) {
      const isToolItself = HIDDEN_TOOLS.some(tool => path === join(PAGES, tool));
      return entry.name === '__tests__' || isToolItself ? [] : sourceFiles(path);
    }
    return /\.tsx?$/.test(entry.name) && !/\.test\.|hiddenTools\.ts$/.test(entry.name) ? [path] : [];
  });
}

it('links to a hidden tool from nowhere on the site', () => {
  const files = sourceFiles(SRC);
  expect(files.length).toBeGreaterThan(500);
  const links = files.flatMap(file =>
    readFileSync(file, 'utf8').split('\n')
      .map((line, i) => (LINK.test(line) ? `${relative(SRC, file)}:${i + 1} ${line.trim()}` : ''))
      .filter(Boolean));
  expect(links).toEqual([]);
  expect(readFileSync(join(SRC, '../public/sitemap.xml'), 'utf8')).not.toMatch(
    new RegExp(`aragora\\.ai(${HIDDEN_TOOLS.join('|')})[/<]`));
});

it('recognizes a link to a hidden tool, and leaves similar addresses alone', () => {
  for (const line of ["href: '/audit'", 'href="/audit/view"', '`/audit/new?documents=${id}`', '`/audit/${id}`']) {
    expect(line).toMatch(LINK);
  }
  for (const line of ["'/audit-trail'", "'/admin/audit'", '`${api}/audit/events`', "'/api/v1/code-review/pr'", "'/reviews'"]) {
    expect(line).not.toMatch(LINK);
  }
  expect(['/audit', '/audit/', '/audit/new?x=1', '/code-review'].every(isHiddenTool)).toBe(true);
  expect(['/audit-trail', '/admin/audit', '/reviews', undefined].some(isHiddenTool)).toBe(false);
});

it.each(HIDDEN_TOOLS)('shows a notice at %s instead of the page', async tool => {
  const folder = join(PAGES, tool);
  expect(existsSync(join(folder, 'page.tsx'))).toBe(true);
  const { default: Layout } = await import(join(folder, 'layout.tsx'));
  const Page = jest.fn(() => null);
  render(<Layout><Page /></Layout>);
  expect(screen.getByRole('heading', { name: 'Not available yet' })).toBeInTheDocument();
  expect(Page).not.toHaveBeenCalled();
});

it('has no link to a hidden tool in the breadcrumbs', () => {
  pathname = '/audit/new';
  const { unmount } = render(<Breadcrumbs />);
  expect(screen.getByText('Audit')).toBeInTheDocument();
  expect(screen.getAllByRole('link').map(a => a.getAttribute('href'))).toEqual(['/']);
  unmount();
  pathname = '/admin/audit/x';
  render(<Breadcrumbs />);
  expect(screen.getByRole('link', { name: 'Audit' })).toHaveAttribute('href', '/admin/audit');
});

it('drops hidden tools from the recent items that the browser saved', async () => {
  const item = (id: string, href?: string) => ({ id, type: 'pages', title: id, href, timestamp: 1 });
  jest.spyOn(Storage.prototype, 'getItem').mockReturnValue(JSON.stringify({
    state: { recentItems: [item('scan', '/security-scan'), item('trail', '/audit-trail'), item('action')] },
    version: 0,
  }));
  await useCommandPaletteStore.persist.rehydrate();
  expect(useCommandPaletteStore.getState().recentItems.map(i => i.id)).toEqual(['trail', 'action']);
});
