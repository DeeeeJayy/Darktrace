import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';

const api = vi.hoisted(() => ({
  isLoggedIn: vi.fn(),
  getMe: vi.fn(),
  login: vi.fn(),
  logout: vi.fn(),
}));

vi.mock('../api', () => api);

import { AuthGate, AuthProvider } from './AuthContext';

beforeEach(() => {
  api.isLoggedIn.mockReturnValue(false);
  api.getMe.mockRejectedValue(new Error('Unauthenticated'));
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('authentication gate', () => {
  it('shows sign-in instead of protected content without a valid cookie session', async () => {
    render(
      <AuthProvider>
        <AuthGate><p>Protected app</p></AuthGate>
      </AuthProvider>
    );

    expect(await screen.findByText('Sign in to continue')).toBeTruthy();
    expect(screen.queryByText('Protected app')).toBeNull();
  });
});
