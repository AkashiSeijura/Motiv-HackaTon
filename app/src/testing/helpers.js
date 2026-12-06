import { createRoot } from 'react-dom/client';
import React from 'react';
import { act as legacyAct, Simulate } from 'react-dom/test-utils';

export const act = React.act || legacyAct;

global.IS_REACT_ACT_ENVIRONMENT = true;

export async function render(element) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => { root.render(element); });
  return { container, unmount: async () => { await act(async () => root.unmount()); container.remove(); } };
}
export function button(container, label) {
  const found = [...container.querySelectorAll('button')].find((b) => b.textContent === label);
  if (!found) throw new Error(`Button not found: ${label}`);
  return found;
}
export async function click(element) { await act(async () => { element.click(); }); }
export async function change(input, value) { await act(async () => { Simulate.change(input, { target: { value } }); }); }
export function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}
