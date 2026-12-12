// SPDX-License-Identifier: GPL-3.0-or-later
// The browser service's content-free call history (src/cassini_talk/call_history.py):
// what the service did with each call signal. A scenario waits on its entries,
// never on a fixed delay (D88), to know the service has processed an event.
import {readFile} from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

// The private harness (run.sh) gives the app, its service and this script one HOME.
export function historyPath() {
 return path.join(process.env.XDG_STATE_HOME || path.join(os.homedir(), '.local/state'), 'cassini/call-history.jsonl');
}

export async function callHistory(event) {
 let data;
 try {data = await readFile(historyPath(), 'utf8');}
 catch (error) {if (error.code === 'ENOENT') return []; throw error;}
 // The service appends whole lines; a line still being written is skipped until it is complete.
 const entries = data.split('\n').filter(Boolean).flatMap(line => {try {return [JSON.parse(line)];} catch {return [];}});
 return event === undefined ? entries : entries.filter(entry => entry.event === event);
}
