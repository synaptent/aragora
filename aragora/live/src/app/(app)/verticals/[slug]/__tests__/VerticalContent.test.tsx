import { render, screen } from '@testing-library/react';
import VerticalContent from '../VerticalContent';

jest.mock('@/components/MatrixRain', () => ({
  Scanlines: () => null,
  CRTVignette: () => null,
}));
jest.mock('@/components/ThemeToggle', () => ({ ThemeToggle: () => null }));

describe('VerticalContent', () => {
  it.each(['legal', 'healthcare', 'finance', 'software', 'research'])(
    'shows no customer quotes or result figures on the %s page',
    (slug) => {
      const { container } = render(<VerticalContent slug={slug} />);

      expect(screen.getByRole('heading', { name: 'Use Cases' })).toBeInTheDocument();
      expect(container.querySelector('blockquote')).toBeNull();
      expect(container.textContent).not.toMatch(/\d\s?%|\b\d+x\b|\d\+|\d°/);
    },
  );

  it('does not call the healthcare analysis HIPAA-compliant', () => {
    const { container } = render(<VerticalContent slug="healthcare" />);

    expect(container.textContent).not.toMatch(/HIPAA[- ]compliant/i);
    expect(screen.getByText('Controls built in')).toBeInTheDocument();
  });
});
