/* Runs on the sound thread. Hands the microphone's samples to the page, exactly as they arrive. */
class Recorder extends AudioWorkletProcessor {
  constructor() {
    super();
    this.block = new Float32Array(4096);
    this.filled = 0;
    this.port.onmessage = () => { this.send(); this.port.postMessage("done"); };
  }
  send() {
    if (this.filled) this.port.postMessage(this.block.slice(0, this.filled));
    this.filled = 0;
  }
  process(inputs) {
    const samples = inputs[0][0]; // one channel; the output is left silent
    if (samples) for (const value of samples) {
      this.block[this.filled++] = value;
      if (this.filled === this.block.length) this.send();
    }
    return true;
  }
}
registerProcessor("recorder", Recorder);
