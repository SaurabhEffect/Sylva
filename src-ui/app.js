const button = document.querySelector('#record');
const status = document.querySelector('#status');
const timer = document.querySelector('#timer');
let startedAt;
let interval;
let recording = false;

async function invoke(command, args = {}) {
  return window.__TAURI__?.core?.invoke
    ? window.__TAURI__.core.invoke('engine_command', { command, args })
    : null;
}

button.addEventListener('click', async () => {
  recording = !recording;
  button.textContent = recording ? 'Stop recording' : 'Start recording';
  status.textContent = recording ? 'Recording locally...' : 'Queued for processing';
  if (recording) {
    const result = await invoke('start_recording');
    if (result === null) status.textContent = 'Preview mode: recording locally...';
    startedAt = Date.now();
    interval = setInterval(() => {
      const seconds = Math.floor((Date.now() - startedAt) / 1000);
      timer.textContent = `${String(Math.floor(seconds / 60)).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
    }, 250);
  } else {
    clearInterval(interval);
    const stopped = await invoke('stop_recording');
    if (stopped?.id) {
      status.textContent = 'Processing offline...';
      await invoke('process', { recording_id: stopped.id });
      status.textContent = 'Transcript ready';
    }
  }
});
