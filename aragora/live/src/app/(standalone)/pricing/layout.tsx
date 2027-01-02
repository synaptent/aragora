import type { Metadata } from 'next';

export const metadata: Metadata = {
  title: 'Pricing — Aragora',
  description:
    'Start free with 10 debates per month. Pro is not available yet. Enterprise plans include SSO, enterprise security controls, and self-hosted deployment.',
  openGraph: {
    title: 'Pricing — Aragora',
    description: 'Start free with 10 debates per month.',
  },
};

export default function PricingLayout({ children }: { children: React.ReactNode }) {
  return children;
}
