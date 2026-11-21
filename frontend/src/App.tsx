import { useState } from 'react';
const modules = ['Dashboard', 'Conversations', 'Support Tickets', 'Knowledge Base', 'Customers', 'Products', 'Settings'];
export function App() {
  const [selected, setSelected] = useState('Dashboard');
  const [menuOpen, setMenuOpen] = useState(false);
  return <div className="min-h-screen lg:grid lg:grid-cols-[260px_1fr]">
    <aside className="bg-slate-950 text-white p-7">
      <a href="#main" className="text-3xl font-bold tracking-tight">bristo<span className="text-teal-300"> ai</span></a>
      <p className="mt-2 text-sm text-slate-400">Customer care workspace</p>
      <button type="button" aria-expanded={menuOpen} aria-controls="workspace-navigation" onClick={() => setMenuOpen(!menuOpen)} className="mt-4 rounded-lg border border-slate-500 px-4 py-2 lg:hidden">Menu</button>
      <nav id="workspace-navigation" aria-label="Workspace" className={(menuOpen ? "flex" : "hidden") + " mt-5 flex-col gap-2 lg:flex"}>
        {modules.map(name => <button key={name} aria-current={selected === name ? 'page' : undefined} onClick={() => { setSelected(name); setMenuOpen(false); }} className={'text-left px-4 py-3 rounded-xl ' + (selected === name ? 'bg-teal-900 text-white' : 'text-slate-300 hover:bg-slate-800')}>{name}</button>)}
      </nav><p className="mt-10 text-sm text-slate-400">Local development / Phase 1</p>
    </aside>
    <main id="main" className="p-6 md:p-12 max-w-6xl w-full">
      <header className="border-b border-slate-200 pb-6 flex flex-wrap justify-between gap-3"><p>Workspace / {selected}</p><span className="text-teal-800">Foundation preview</span></header>
      <p className="mt-10 uppercase tracking-widest text-sm text-teal-700 font-semibold">Bristo AI</p>
      <h1 className="mt-3 text-4xl md:text-5xl font-semibold tracking-tight">{selected === 'Dashboard' ? 'Customer care, together.' : selected}</h1>
      <p className="mt-5 text-slate-600 max-w-2xl leading-7">A shared workspace for multilingual support. This module is a development placeholder; business workflows are not available yet.</p>
      <div className="my-8 border border-amber-200 bg-amber-50 text-amber-950 rounded-xl p-5">No official product data, policies or customer records have been loaded. No live services are connected.</div>
      <section aria-label="Project readiness" className="grid md:grid-cols-3 gap-5">
        {[[ 'Knowledge base', 'Awaiting approved content' ], ['Staff access', 'Authentication planned'], ['Messaging channels', 'Meta invitation pending']].map(([title, detail]) => <article className="card" key={title}><h2 className="font-semibold">{title}</h2><p className="mt-4 text-slate-600">{detail}</p><p className="mt-5 text-sm text-teal-800">Development placeholder</p></article>)}
      </section>
      <section className="card mt-6"><h2 className="text-xl font-semibold">Designed for multilingual support</h2><div className="mt-5 flex flex-wrap gap-3">{['English', '\u0dc3\u0dd2\u0d82\u0dc4\u0dbd', '\u0ba4\u0bae\u0bbf\u0bb4\u0bcd', 'Mixed language'].map(l => <span key={l} className="bg-slate-100 rounded-lg px-4 py-2">{l}</span>)}</div><p className="mt-5 text-slate-600">AI responses and language handling will be implemented in a later phase.</p></section>
    </main>
  </div>;
}
