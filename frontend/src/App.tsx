import { BrowserRouter, Link, Navigate, Route, Routes, useLocation } from 'react-router-dom';
import { ErrorBoundary } from './components/ErrorBoundary';
import { ToastProvider } from './components/Toasts';
import { AuthProvider, RequireAuth, RequireOwner, useAuth } from './lib/auth';
import { LiveProvider } from './lib/live';
import { StationDeletionProvider } from './lib/station-deletion';
import { AudioProvider } from './lib/audio';
import { StationLifecycleProvider } from './lib/station-lifecycle';
import { PlatformOpsProvider } from './lib/platform-ops';
import { AdminIndex, AdminLayout } from './admin/AdminLayout';
import { LoginPage } from './admin/LoginPage';
import { OverviewPage } from './admin/OverviewPage';
import { LibraryPage } from './admin/LibraryPage';
import { PlaylistsPage } from './admin/PlaylistsPage';
import { PlaylistDetailPage } from './admin/PlaylistDetailPage';
import { SchedulePage } from './admin/SchedulePage';
import { SettingsPage } from './admin/SettingsPage';
import { AllStationsPage } from './admin/AllStationsPage';
import { PlatformPage } from './admin/PlatformPage';
import { AdminsPage } from './admin/AdminsPage';
import { SettingsIndexRedirect, StationSettingsRoute } from './admin/SettingsHub';
import { InviteAcceptPage } from './admin/InviteAcceptPage';
import { ResetPasswordPage } from './admin/ResetPasswordPage';
import { PublicPlayerPage } from './public/PublicPlayerPage';

function NotFoundPage() {
  return (
    <div className="fatal">
      <h1>Страница не найдена</h1>
      <p>Адрес изменился или введён с ошибкой. Вернитесь к плееру или в панель управления.</p>
      <div className="state__action">
        <Link className="btn btn--primary btn--md" to="/">
          <span className="btn__label">Публичный плеер</span>
        </Link>
        <Link className="btn btn--ghost btn--md" to="/admin">
          <span className="btn__label">Панель управления</span>
        </Link>
      </div>
    </div>
  );
}

function AdminEntry() {
  const { state } = useAuth();
  const location = useLocation();
  if (state === 'loading') {
    return (
      <div className="page-loader" role="status" aria-live="polite">
        <span className="spinner" aria-hidden="true" />
        <span>Проверка сессии…</span>
      </div>
    );
  }
  if (state === 'guest') return <LoginPage />;
  const from = (location.state as { from?: string } | null)?.from;
  const safeFrom =
    from && /^\/admin(?:\/|$)/.test(from) && !from.startsWith('/admin/login') && from !== '/admin'
      ? from
      : null;
  if (safeFrom) return <Navigate to={safeFrom} replace />;
  return <AdminIndex />;
}

function AdminLoginRoute() {
  const { state } = useAuth();
  if (state === 'authenticated') return <Navigate to="/admin" replace />;
  return <LoginPage />;
}

export function App() {
  return (
    <ErrorBoundary>
      <BrowserRouter>
        <ToastProvider>
          <AuthProvider>
            <LiveProvider>
              <StationDeletionProvider>
              <AudioProvider>
                <StationLifecycleProvider>
                  <PlatformOpsProvider>
                <Routes>
                  <Route path="/" element={<PublicPlayerPage />} />
                  <Route path="/:slug" element={<PublicPlayerPage />} />
                  <Route path="/admin" element={<AdminEntry />} />
                  <Route path="/admin/login" element={<AdminLoginRoute />} />
                  <Route
                    element={
                      <RequireAuth>
                        <AdminLayout />
                      </RequireAuth>
                    }
                  >
                    <Route path="/admin/stations/:slug">
                      <Route index element={<OverviewPage />} />
                      <Route path="library" element={<LibraryPage />} />
                      <Route path="playlists" element={<PlaylistsPage />} />
                      <Route path="playlists/:id" element={<PlaylistDetailPage />} />
                      <Route path="schedule" element={<SchedulePage />} />
                      <Route path="settings" element={<SettingsPage />} />
                    </Route>
                    <Route path="/admin/all-stations" element={<AllStationsPage />} />
                    <Route path="/admin/settings" element={<SettingsIndexRedirect />} />
                    <Route path="/admin/settings/station" element={<StationSettingsRoute />} />
                    <Route
                      path="/admin/settings/admins"
                      element={
                        <RequireOwner>
                          <AdminsPage />
                        </RequireOwner>
                      }
                    />
                    <Route
                      path="/admin/settings/platform"
                      element={
                        <RequireOwner>
                          <PlatformPage />
                        </RequireOwner>
                      }
                    />
                    <Route path="/admin/admins" element={<Navigate to="/admin/settings/admins" replace />} />
                    <Route
                      path="/admin/platform/*"
                      element={<Navigate to="/admin/settings/platform" replace />}
                    />
                  </Route>
                  <Route path="/invite/:token" element={<InviteAcceptPage />} />
                  <Route path="/reset/:token" element={<ResetPasswordPage />} />
                  <Route path="*" element={<NotFoundPage />} />
                </Routes>
                  </PlatformOpsProvider>
                </StationLifecycleProvider>
              </AudioProvider>
              </StationDeletionProvider>
            </LiveProvider>
          </AuthProvider>
        </ToastProvider>
      </BrowserRouter>
    </ErrorBoundary>
  );
}
