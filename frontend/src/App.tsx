import React, { useEffect, useState } from 'react';
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom';
import { AuthProvider, useAuth } from './context/AuthContext';
import { ToastProvider } from './context/ToastContext';
import { Layout } from './components/Layout';
import { AssistantDrawer } from './components/AssistantDrawer';
import { AuthPage } from './pages/AuthPage';
import { VerifyEmailPage } from './pages/VerifyEmailPage';
import { ResetPasswordPage } from './pages/ResetPasswordPage';
import { DashboardsPage } from './pages/DashboardsPage';
import { DashboardViewPage } from './pages/DashboardViewPage';
import { DatasetsPage } from './pages/DatasetsPage';
import { UploadPage } from './pages/UploadPage';
import { SettingsPage } from './pages/SettingsPage';
import { PublicSharePage } from './pages/PublicSharePage';
import { apiFetch } from './lib/api';
import type { Dataset } from './types';

const ProtectedShell: React.FC<{ isDark: boolean; onToggleTheme: () => void }> = ({ isDark, onToggleTheme }) => {
  const { user, loading } = useAuth();
  const [assistantOpen, setAssistantOpen] = useState(false);
  const [assistantDatasetId, setAssistantDatasetId] = useState<string | undefined>(undefined);
  const [datasets, setDatasets] = useState<Dataset[]>([]);

  useEffect(() => {
    if (!user || !assistantOpen) return;
    apiFetch<Dataset[]>('/datasets').then(setDatasets).catch(() => {});
  }, [user, assistantOpen]);

  if (loading) {
    return (
      <div className="min-h-screen flex items-center justify-center bg-surface text-sm text-ink-muted">
        Loading DataVision AI...
      </div>
    );
  }
  if (!user) return <Navigate to="/login" replace />;

  return (
    <Layout isDark={isDark} onToggleTheme={onToggleTheme} onOpenAssistant={() => setAssistantOpen(true)}>
      <Routes>
        <Route path="/" element={<DashboardsPage />} />
        <Route
          path="/dashboards/:id"
          element={
            <DashboardViewPage
              isDark={isDark}
              onOpenAssistantForDataset={(dsId) => {
                setAssistantDatasetId(dsId);
                setAssistantOpen(true);
              }}
            />
          }
        />
        <Route path="/datasets" element={<DatasetsPage />} />
        <Route path="/upload" element={<UploadPage />} />
        <Route path="/settings" element={<SettingsPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
      <AssistantDrawer
        open={assistantOpen}
        onClose={() => setAssistantOpen(false)}
        datasets={datasets}
        defaultDatasetId={assistantDatasetId}
        isDark={isDark}
      />
    </Layout>
  );
};

export const App: React.FC = () => {
  const [isDark, setIsDark] = useState<boolean>(() => {
    const saved = localStorage.getItem('dv_theme');
    return saved ? saved === 'dark' : true;
  });

  useEffect(() => {
    document.documentElement.classList.toggle('dark', isDark);
    localStorage.setItem('dv_theme', isDark ? 'dark' : 'light');
  }, [isDark]);

  return (
    <ToastProvider>
      <AuthProvider>
        <BrowserRouter>
          <Routes>
            <Route path="/login" element={<AuthPage initialMode="login" />} />
            <Route path="/register" element={<AuthPage initialMode="register" />} />
            <Route path="/verify-email" element={<VerifyEmailPage />} />
            <Route path="/forgot-password" element={<ResetPasswordPage />} />
            <Route path="/reset-password" element={<ResetPasswordPage />} />
            <Route path="/share/:token" element={<PublicSharePage />} />
            <Route path="/*" element={<ProtectedShell isDark={isDark} onToggleTheme={() => setIsDark((v) => !v)} />} />
          </Routes>
        </BrowserRouter>
      </AuthProvider>
    </ToastProvider>
  );
};

export default App;
