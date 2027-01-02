'use client';

import { useState, useEffect, Suspense } from 'react';
import { useSearchParams, useRouter } from 'next/navigation';
import Link from 'next/link';
import { Scanlines, CRTVignette } from '@/components/MatrixRain';
import { AsciiBannerCompact } from '@/components/AsciiBanner';
import { ThemeToggle } from '@/components/ThemeToggle';
import { BackendSelector, useBackend } from '@/components/BackendSelector';
import { NotAvailable, unavailableReason } from '@/components/shared/ServerValue';
import { useAuth } from '@/context/AuthContext';
import { useSWRFetch } from '@/hooks/useSWRFetch';
import { auditRequest, requestProblem } from '../auditSessions';

interface Document {
  id: string;
  filename: string;
  // The server leaves these out of some answers.
  status?: string;
  chunk_count?: number;
}

const AUDIT_TYPES = [
  { id: 'security', name: 'Security', description: 'Detect exposed credentials, injection risks, data exposure' },
  { id: 'compliance', name: 'Compliance', description: 'Check GDPR, HIPAA, SOC2 compliance issues' },
  { id: 'consistency', name: 'Consistency', description: 'Find contradictions, outdated references' },
  { id: 'quality', name: 'Quality', description: 'Identify ambiguity, missing documentation' },
];

const MODELS = [
  { id: 'gemini-3-pro', name: 'Gemini 3 Pro', description: '1M token context - best for large documents' },
  { id: 'claude-3.5-sonnet', name: 'Claude 3.5 Sonnet', description: 'Deep reasoning for complex analysis' },
  { id: 'gpt-4-turbo', name: 'GPT-4 Turbo', description: 'Balanced performance and accuracy' },
];

function NewAuditContent() {
  const searchParams = useSearchParams();
  const router = useRouter();
  const { config: backendConfig } = useBackend();
  const { tokens } = useAuth();

  const [selectedDocs, setSelectedDocs] = useState<Set<string>>(new Set());
  const [selectedTypes, setSelectedTypes] = useState<Set<string>>(new Set(['security', 'compliance', 'consistency', 'quality']));
  const [selectedModel, setSelectedModel] = useState('gemini-3-pro');
  const [sessionName, setSessionName] = useState('');
  const [creating, setCreating] = useState(false);
  const [createdId, setCreatedId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const docIds = searchParams.get('documents');
    if (docIds) {
      setSelectedDocs(new Set(docIds.split(',')));
    }
  }, [searchParams]);

  const {
    data: documentsAnswer,
    error: documentsError,
    isLoading: loading,
  } = useSWRFetch<{ documents?: Document[] }>('/api/documents', { baseUrl: backendConfig.api });
  const documents = Array.isArray(documentsAnswer?.documents)
    ? documentsAnswer.documents.filter((d) => !d.status || d.status === 'completed')
    : null;

  const handleCreate = async () => {
    if (selectedDocs.size === 0) {
      setError('Select at least one document');
      return;
    }

    setCreating(true);
    setError(null);

    let problem = 'The audit was not created.';
    try {
      const response = await auditRequest(`${backendConfig.api}/api/audit/sessions`, tokens?.access_token, {
        method: 'POST',
        body: JSON.stringify({
          name: sessionName || undefined,
          document_ids: Array.from(selectedDocs),
          audit_types: Array.from(selectedTypes),
          model: selectedModel,
        }),
      });
      const { id } = await response.json();

      setCreatedId(id);
      problem = 'The audit was created, but it did not start.';
      await auditRequest(`${backendConfig.api}/api/audit/sessions/${id}/start`, tokens?.access_token, {
        method: 'POST',
      });
      router.push(`/audit/view?id=${id}`);
    } catch (err) {
      setError(`${problem} ${requestProblem(err)}`);
    } finally {
      setCreating(false);
    }
  };

  const chunks = (documents ?? [])
    .filter((d) => selectedDocs.has(d.id))
    .flatMap((d) => d.chunk_count ?? []);
  const totalChunks = chunks.reduce((sum, count) => sum + count, 0);

  return (
    <div className="min-h-screen bg-background">
      <Scanlines />
      <CRTVignette />

      <header className="border-b border-border bg-surface/50 backdrop-blur-sm sticky top-0 z-40">
        <div className="container mx-auto px-4 py-3 flex items-center justify-between">
          <div className="flex items-center gap-4">
            <Link href="/" className="hover:text-accent">
              <AsciiBannerCompact />
            </Link>
            <span className="text-muted font-theme-data text-sm">{'//'} NEW AUDIT</span>
          </div>
          <div className="flex items-center gap-3">
            <BackendSelector />
            <ThemeToggle />
          </div>
        </div>
      </header>

      <main className="container mx-auto px-4 py-6 max-w-4xl">
        <div className="mb-6">
          <h1 className="text-2xl font-theme-data mb-2">CREATE AUDIT SESSION</h1>
          <p className="text-muted">Configure and start a new document audit</p>
        </div>

        {error && (
          <div role="alert" className="card p-4 mb-6 border-acid-red bg-acid-red/10">
            <div className="flex items-center gap-2 text-acid-red">
              <span>⚠️</span>
              <span className="font-theme-data text-sm">{error}</span>
              {createdId && (
                <Link href={`/audit/view?id=${createdId}`} className="underline text-sm">Open it</Link>
              )}
              <button onClick={() => setError(null)} className="ml-auto">✕</button>
            </div>
          </div>
        )}

        {/* Session Name */}
        <div className="card p-4 mb-4">
          <label className="block text-sm font-theme-data text-muted mb-2">SESSION NAME (optional)</label>
          <input
            type="text"
            value={sessionName}
            onChange={(e) => setSessionName(e.target.value)}
            placeholder="My Audit Session"
            className="input w-full"
          />
        </div>

        {/* Document Selection */}
        <div className="card p-4 mb-4">
          <label className="block text-sm font-theme-data text-muted mb-2">
            SELECT DOCUMENTS ({selectedDocs.size} selected
            {chunks.length > 0 && `, ${totalChunks.toLocaleString()} chunks`})
          </label>
          {loading ? (
            <div className="p-4 text-center text-muted animate-pulse">Loading...</div>
          ) : documentsError || !documents ? (
            <div role="alert" className="p-4 text-center">
              <NotAvailable reason={unavailableReason(documentsError)} />
            </div>
          ) : documents.length === 0 ? (
            <div className="p-4 text-center">
              <div className="text-muted mb-2">No processed documents available</div>
              <Link href="/documents" className="text-accent hover:underline">Upload documents →</Link>
            </div>
          ) : (
            <div className="max-h-64 overflow-y-auto space-y-2">
              {documents.map((doc) => (
                <label key={doc.id} className="flex items-center gap-3 p-2 hover:bg-surface rounded cursor-pointer">
                  <input
                    type="checkbox"
                    checked={selectedDocs.has(doc.id)}
                    onChange={(e) => {
                      const next = new Set(selectedDocs);
                      if (e.target.checked) {
                        next.add(doc.id);
                      } else {
                        next.delete(doc.id);
                      }
                      setSelectedDocs(next);
                    }}
                    className="rounded"
                  />
                  <div className="flex-1 min-w-0">
                    <div className="font-theme-data text-sm truncate">{doc.filename}</div>
                    {doc.chunk_count !== undefined && (
                      <div className="text-xs text-muted">{doc.chunk_count} chunks</div>
                    )}
                  </div>
                </label>
              ))}
            </div>
          )}
        </div>

        {/* Audit Types */}
        <div className="card p-4 mb-4">
          <label className="block text-sm font-theme-data text-muted mb-2">AUDIT TYPES</label>
          <div className="grid grid-cols-2 gap-3">
            {AUDIT_TYPES.map((type) => (
              <label key={type.id} className={`flex items-start gap-3 p-3 rounded border cursor-pointer transition-colors ${selectedTypes.has(type.id) ? 'border-accent bg-accent/10' : 'border-border hover:border-accent/50'}`}>
                <input
                  type="checkbox"
                  checked={selectedTypes.has(type.id)}
                  onChange={(e) => {
                    const next = new Set(selectedTypes);
                    if (e.target.checked) {
                      next.add(type.id);
                    } else {
                      next.delete(type.id);
                    }
                    setSelectedTypes(next);
                  }}
                  className="mt-1 rounded"
                />
                <div>
                  <div className="font-theme-data text-sm">{type.name}</div>
                  <div className="text-xs text-muted">{type.description}</div>
                </div>
              </label>
            ))}
          </div>
        </div>

        {/* Model Selection */}
        <div className="card p-4 mb-6">
          <label className="block text-sm font-theme-data text-muted mb-2">PRIMARY MODEL</label>
          <div className="space-y-2">
            {MODELS.map((model) => (
              <label key={model.id} className={`flex items-start gap-3 p-3 rounded border cursor-pointer transition-colors ${selectedModel === model.id ? 'border-accent bg-accent/10' : 'border-border hover:border-accent/50'}`}>
                <input
                  type="radio"
                  name="model"
                  value={model.id}
                  checked={selectedModel === model.id}
                  onChange={(e) => setSelectedModel(e.target.value)}
                  className="mt-1"
                />
                <div>
                  <div className="font-theme-data text-sm">{model.name}</div>
                  <div className="text-xs text-muted">{model.description}</div>
                </div>
              </label>
            ))}
          </div>
        </div>

        {/* Actions */}
        <div className="flex items-center justify-between">
          <Link href="/audit" className="btn btn-ghost">← Back to Dashboard</Link>
          <button
            onClick={handleCreate}
            disabled={selectedDocs.size === 0 || selectedTypes.size === 0 || creating || createdId !== null}
            className="btn btn-primary"
          >
            {creating ? 'CREATING...' : '🔍 START AUDIT'}
          </button>
        </div>
      </main>
    </div>
  );
}

export default function NewAuditPage() {
  return (
    <Suspense fallback={<div className="min-h-screen bg-background flex items-center justify-center"><span className="text-muted animate-pulse">Loading...</span></div>}>
      <NewAuditContent />
    </Suspense>
  );
}
