import React from 'react';
import ReactDOM from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import App from './App';
import MobileTaskPage from './MobileTaskPage';
import { api } from './api';

const queryClient = new QueryClient({
  defaultOptions: {
    queries: { retry: 1, refetchOnWindowFocus: false, staleTime: 10_000 },
  },
});

const root = ReactDOM.createRoot(document.getElementById('root')!);

async function boot() {
  const release = document.querySelector<HTMLMetaElement>('meta[name=kernel-release]');
  if (release) {
    const ready = await api<{ service: string; build: string; instance: string }>('/api/v1/workbench/ready', { cache: 'no-store' });
    if (ready.service !== 'ceo-agent-kernel' || ready.build !== import.meta.env.VITE_KERNEL_BUILD ||
        release.content !== `${ready.build}/${ready.instance}`)
      throw new Error('工作台版本或数据实例与 Kernel 不一致，请核对部署。');
  }
  root.render(
    <React.StrictMode>
      <QueryClientProvider client={queryClient}>
        <BrowserRouter>
          {window.location.pathname === '/mobile' ? <MobileTaskPage /> : <App />}
        </BrowserRouter>
      </QueryClientProvider>
    </React.StrictMode>,
  );
}

void boot().catch(error => root.render(<main role="alert">工作台连接失败。{String(error.message)}
  <button onClick={() => location.reload()}>重试</button></main>));

if ('serviceWorker' in navigator && import.meta.env.PROD) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js').catch(() => {
      // Installation is optional; the online console remains usable without it.
    });
  });
}
