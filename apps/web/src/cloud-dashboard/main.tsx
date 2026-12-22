import { createRoot } from 'react-dom/client';
import { Dashboard, exchangeTicket } from './Dashboard';
import './dashboard.css';

const session = exchangeTicket();
createRoot(document.getElementById('root')!).render(<Dashboard session={session} />);
