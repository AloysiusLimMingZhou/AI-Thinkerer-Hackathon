// One-time setup: opens the bot's own Chrome profile so you can sign in to the
// bot's Google account by hand. This is plain Chrome, not automated, so Google
// sign-in works normally. Close the window when you are done.
import {spawn} from 'node:child_process';
import {existsSync,mkdirSync} from 'node:fs';
import path from 'node:path';
import {fileURLToPath} from 'node:url';
const root=path.resolve(path.dirname(fileURLToPath(import.meta.url)),'../../..');
const chrome=process.env.MEET_CHROME_EXECUTABLE||['C:/Program Files/Google/Chrome/Application/chrome.exe','C:/Program Files (x86)/Google/Chrome/Application/chrome.exe',
 path.join(process.env.LOCALAPPDATA||'','Google/Chrome/Application/chrome.exe'),'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome','/usr/bin/google-chrome'].find(p=>p&&existsSync(p));
if(!chrome){console.error('Chrome was not found. Set MEET_CHROME_EXECUTABLE to chrome.exe.');process.exit(1);}
const profile=path.resolve(root,process.env.MEET_PROFILE_DIR||'data/meet-profile');
mkdirSync(profile,{recursive:true});
spawn(chrome,['--user-data-dir='+profile,'--no-first-run','--no-default-browser-check','https://accounts.google.com/'],{detached:true,stdio:'ignore'}).unref();
console.log('Opened the bot Chrome profile at '+profile);
console.log('Sign in to the bot Google account there, then close that window before sending the bot to a meeting.');
