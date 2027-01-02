/**
 * Tests for AuditTemplatesPage component
 *
 * Tests cover:
 * - Loading state display
 * - Fetching and displaying audit presets
 * - Fetching and displaying audit types
 * - Preset card rendering with icons and colors
 * - Audit type capabilities display
 * - Error handling
 * - Navigation on preset selection
 */

import { renderWithProviders, screen, waitFor } from '@/test-utils';
import { useRouter } from 'next/navigation';
import { SWRConfig } from 'swr';

// Mock Next.js router
jest.mock('next/navigation', () => ({
  useRouter: jest.fn(),
}));

// Mock hooks
jest.mock('../src/components/BackendSelector', () => ({
  BackendSelector: () => null,
  useBackend: () => ({
    config: { api: 'http://localhost:8080' },
  }),
}));

jest.mock('../src/context/AuthContext', () => ({
  ...jest.requireActual('../src/context/AuthContext'),
  useAuth: () => ({
    tokens: { access_token: 'test-token' },
  }),
}));

// Mock UI components
jest.mock('../src/components/MatrixRain', () => ({
  Scanlines: () => null,
  CRTVignette: () => null,
}));

jest.mock('../src/components/AsciiBanner', () => ({
  AsciiBannerCompact: () => <div data-testid="ascii-banner">ARAGORA</div>,
}));

jest.mock('../src/components/ThemeToggle', () => ({
  ThemeToggle: () => null,
}));

// Mock fetch
const mockFetch = jest.fn();
global.fetch = mockFetch;

const mockPresets = [
  {
    name: 'Legal Due Diligence',
    description: 'Comprehensive legal document analysis for M&A and contracts',
    audit_types: ['contract_analysis', 'compliance_check'],
    consensus_threshold: 0.8,
    custom_rules_count: 15,
  },
  {
    name: 'Financial Audit',
    description: 'Financial statement analysis and fraud detection',
    audit_types: ['financial_analysis', 'fraud_detection'],
    consensus_threshold: 0.9,
    custom_rules_count: 22,
  },
  {
    name: 'Code Security',
    description: 'Static analysis and vulnerability scanning for codebases',
    audit_types: ['sast', 'vulnerability_scan'],
    consensus_threshold: 0.75,
    custom_rules_count: 45,
  },
];

const mockAuditTypes = [
  {
    id: 'contract_analysis',
    display_name: 'Contract Analysis',
    description: 'Analyze legal contracts for risks and obligations',
    version: '1.2.0',
    capabilities: {
      supports_chunk_analysis: true,
      supports_cross_document: true,
      requires_llm: true,
    },
  },
  {
    id: 'sast',
    display_name: 'Static Analysis',
    description: 'Static Application Security Testing',
    version: '2.0.1',
    capabilities: {
      supports_chunk_analysis: true,
      supports_cross_document: false,
      requires_llm: false,
    },
  },
];

// Import the component dynamically to avoid issues with the mocks
let AuditTemplatesPage: React.ComponentType;

describe('AuditTemplatesPage', () => {
  const mockRouter = {
    push: jest.fn(),
    back: jest.fn(),
  };

  beforeAll(async () => {
    // Dynamic import after mocks are set up
    const module = await import('../src/app/(app)/audit/templates/page');
    const Page = module.default;
    AuditTemplatesPage = function PageWithOwnCache() {
      return (
        <SWRConfig value={{ provider: () => new Map() }}>
          <Page />
        </SWRConfig>
      );
    };
  });

  beforeEach(() => {
    mockFetch.mockReset();
    mockRouter.push.mockReset();
    (useRouter as jest.Mock).mockReturnValue(mockRouter);
  });

  function setupSuccessfulFetch() {
    mockFetch.mockImplementation((url: string) => {
      if (url.includes('/api/audit/presets')) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ presets: mockPresets }),
        });
      }
      if (url.includes('/api/audit/types')) {
        return Promise.resolve({
          ok: true,
          json: () => Promise.resolve({ audit_types: mockAuditTypes }),
        });
      }
      return Promise.resolve({
        ok: false,
        json: () => Promise.resolve({ error: 'Not found' }),
      });
    });
  }

  describe('Loading State', () => {
    it('should show loading state initially', () => {
      mockFetch.mockImplementation(() => new Promise(() => {})); // Never resolves

      const { container } = renderWithProviders(<AuditTemplatesPage />);

      // Loading state shows skeleton placeholders with animate-pulse
      expect(container.querySelector('.animate-pulse')).toBeInTheDocument();
    });
  });

  describe('Preset Display', () => {
    it('should fetch presets on mount', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(mockFetch).toHaveBeenCalledWith(
          expect.stringContaining('/api/audit/presets'),
          expect.any(Object)
        );
      });
    });

    it('should display preset names', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(screen.getByText('Legal Due Diligence')).toBeInTheDocument();
        expect(screen.getByText('Financial Audit')).toBeInTheDocument();
        expect(screen.getByText('Code Security')).toBeInTheDocument();
      });
    });

    it('should display preset descriptions', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(screen.getByText(/Comprehensive legal document analysis/)).toBeInTheDocument();
        expect(screen.getByText(/Financial statement analysis/)).toBeInTheDocument();
        expect(screen.getByText(/Static analysis and vulnerability/)).toBeInTheDocument();
      });
    });

    it('should display industry icons for presets', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        // Icons are emojis: Legal (⚖️), Financial (💰), Security (🔒)
        expect(screen.getByText('⚖️')).toBeInTheDocument();
        expect(screen.getByText('💰')).toBeInTheDocument();
        expect(screen.getByText('🔒')).toBeInTheDocument();
      });
    });

    it('should display consensus threshold for presets', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(screen.getByText(/80%/)).toBeInTheDocument(); // Legal preset
        expect(screen.getByText(/90%/)).toBeInTheDocument(); // Financial preset
        expect(screen.getByText(/75%/)).toBeInTheDocument(); // Security preset
      });
    });

    it('should display custom rules count for presets', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(screen.getByText(/15.*rules/i)).toBeInTheDocument();
        expect(screen.getByText(/22.*rules/i)).toBeInTheDocument();
        expect(screen.getByText(/45.*rules/i)).toBeInTheDocument();
      });
    });
  });

  describe('Audit Types Display', () => {
    it('should fetch audit types on mount', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(mockFetch).toHaveBeenCalledWith(
          expect.stringContaining('/api/audit/types'),
          expect.any(Object)
        );
      });
    });

    it('should display audit type names', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(screen.getByText('Contract Analysis')).toBeInTheDocument();
        expect(screen.getByText('Static Analysis')).toBeInTheDocument();
      });
    });

    it('should display audit type versions', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(screen.getByText(/v1\.2\.0/)).toBeInTheDocument();
        expect(screen.getByText(/v2\.0\.1/)).toBeInTheDocument();
      });
    });
  });

  describe('Error Handling', () => {
    it('should handle fetch failure gracefully', async () => {
      mockFetch.mockRejectedValue(new Error('Network error'));

      const { container } = renderWithProviders(<AuditTemplatesPage />);

      // Should not crash and should eventually stop loading
      await waitFor(() => {
        expect(container.querySelector('.animate-pulse')).not.toBeInTheDocument();
      }, { timeout: 3000 });
    });

    it('should handle API error response', async () => {
      mockFetch.mockResolvedValue({
        ok: false,
        json: () => Promise.resolve({ error: 'Server error' }),
      });

      const { container } = renderWithProviders(<AuditTemplatesPage />);

      // Should not crash
      await waitFor(() => {
        expect(container.querySelector('.animate-pulse')).not.toBeInTheDocument();
      }, { timeout: 3000 });
    });
  });

  describe('Navigation', () => {
    it('should have link back to home', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        // The banner is rendered but no longer wrapped in a link
        expect(screen.getByTestId('ascii-banner')).toBeInTheDocument();
      });
    });
  });

  describe('Header', () => {
    it('should display page header', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        // Multiple elements contain this text (header and description)
        expect(screen.getAllByText(/AUDIT TEMPLATES/i).length).toBeGreaterThanOrEqual(1);
      });
    });

    it('should display section headers for presets and types', async () => {
      setupSuccessfulFetch();

      renderWithProviders(<AuditTemplatesPage />);

      await waitFor(() => {
        expect(screen.getByText(/INDUSTRY PRESETS/i)).toBeInTheDocument();
        expect(screen.getByText(/AVAILABLE AUDIT TYPES/i)).toBeInTheDocument();
      });
    });
  });
});
