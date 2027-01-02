import { act, fireEvent, render, screen } from '@testing-library/react';
import { DependencySecurityPanel } from '../DependencySecurityPanel';

const analysis = {
  project_name: 'sample',
  project_version: '1.0',
  package_managers: ['pip'],
  total_dependencies: 1,
  direct_dependencies: 1,
  transitive_dependencies: 0,
  dev_dependencies: 0,
  dependencies: [],
};

it('says "no license conflicts" only after the server has checked', async () => {
  const answers = [analysis, {}, { conflicts: [] }];
  global.fetch = jest.fn(async () => ({
    json: async () => ({ status: 'success', data: answers.shift() }),
  })) as unknown as typeof fetch;
  render(<DependencySecurityPanel apiBase="" repoPath="/srv/sample" />);

  await act(async () => void fireEvent.click(screen.getByRole('button', { name: 'Analyze' })));
  fireEvent.click(screen.getByRole('button', { name: /^licenses/i }));
  const check = screen.getByRole('button', { name: 'Check Licenses' });
  await act(async () => void fireEvent.click(check));
  expect(screen.getByText('Failed to check licenses')).toBeInTheDocument();
  expect(screen.queryByText(/no license conflicts/i)).not.toBeInTheDocument();

  await act(async () => void fireEvent.click(check));
  expect(screen.getByText(/no license conflicts/i)).toBeInTheDocument();
});
