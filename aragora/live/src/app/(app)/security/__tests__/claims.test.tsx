import { render, screen } from '@testing-library/react';
import VerticalContent from '../../verticals/[slug]/VerticalContent';
import PrivacyPage from '../../privacy/page';
import SecurityPage from '../page';

jest.mock('@/components/MatrixRain', () => ({
  Scanlines: () => null,
  CRTVignette: () => null,
}));
jest.mock('@/components/ThemeToggle', () => ({ ThemeToggle: () => null }));

const REPORT_URL = 'https://github.com/synaptent/aragora/security/advisories/new';

/** Claims of a certification or a guarantee that nobody has assessed. */
const UNASSESSED =
  /(GDPR|CCPA|HIPAA|SOC 2)[- ](compliant|ready|certified)|full compliance|audited by third party|all stored data|no unencrypted|complete data isolation|industry-standard|controls (implemented|built in)/i;

it('says on the security page what has not been assessed', () => {
  const { container } = render(<SecurityPage />);

  expect(container.textContent).not.toMatch(UNASSESSED);
  expect(screen.getByText('Not certified')).toBeInTheDocument();
  expect(screen.getByText('Not assessed')).toBeInTheDocument();
});

it('sends vulnerability reports to private reporting on GitHub', () => {
  const { container } = render(<SecurityPage />);

  const links = ['Report it privately on GitHub', 'Report on GitHub', 'Report a vulnerability'];
  for (const name of links) {
    expect(screen.getByRole('link', { name })).toHaveAttribute('href', REPORT_URL);
  }
  expect(container.innerHTML).not.toContain('security@aragora.ai');
  expect(screen.getByRole('link', { name: 'privacy@aragora.ai' })).toHaveAttribute(
    'href',
    'mailto:privacy@aragora.ai',
  );
});

it('claims no audit or full compliance on the privacy page', () => {
  const { container } = render(<PrivacyPage />);

  // "SOC 2 certified" there describes the hosting providers, not Aragora.
  expect(container.textContent?.replace('SOC 2 certified', '')).not.toMatch(UNASSESSED);
  expect(screen.getByText(/has not been audited for SOC 2/)).toBeInTheDocument();
});

it.each(['legal', 'healthcare', 'finance', 'software', 'research'])(
  'says on the %s page that the listed frameworks are checks and templates',
  (slug) => {
    const { container } = render(<VerticalContent slug={slug} />);

    expect(screen.getByRole('heading', { name: 'Compliance Checks and Templates' })).toBeInTheDocument();
    expect(screen.getByText(/are not a certification/)).toBeInTheDocument();
    expect(container.textContent).not.toMatch(UNASSESSED);
    expect(container.textContent).not.toMatch(/FTC|GDPR-Health|ORCID|Open Access/);
  },
);
