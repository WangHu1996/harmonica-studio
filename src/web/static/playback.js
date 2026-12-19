"use strict";
// 三个页面共享的本地传输控制。只传乐谱事件和控制值，不向服务上传整曲 PCM。
var NativeAudio;
(function (NativeAudio) {
    let send;
    let current = null;
    let serial = 0;
    let pending = Promise.resolve();
    let selector;
    let configured = false;
    function setup(available, token, custom) {
        if (configured)
            return;
        configured = true;
        selector = document.getElementById("audioBackend");
        selector.value = available ? "native" : "web";
        selector.disabled = !available;
        send = custom ?? (async (body) => {
            const response = await fetch("engine", { method: "POST", headers: { "X-Review-Key": token },
                keepalive: body.action === "stop", body: JSON.stringify(body) });
            const result = await response.json();
            if (!response.ok)
                throw Error(result.error || "音频引擎请求失败");
            return result;
        });
        window.addEventListener("pagehide", stop);
    }
    NativeAudio.setup = setup;
    function enabled() { return configured && selector.value === "native"; }
    NativeAudio.enabled = enabled;
    class Transport {
        schedule() {
            this.timer = window.setTimeout(() => this.inFlight = this.poll(), 50);
        }
        async finish() {
            if (this.done || this.finishing)
                return;
            this.finishing = true;
            clearTimeout(this.timer);
            // 先消费在途响应，再让后端停止采集并返回最后一块，避免重叠或漏帧。
            await this.inFlight;
            if (this.done)
                return;
            try {
                const last = await send({ action: "finish", session: this.session });
                if (last.capture)
                    this.capture?.(last.capture);
                this.done = true;
            }
            catch (error) {
                this.stop();
                throw error;
            }
        }
        // 键盘事件立即发送，不等 50 ms 的进度轮询。
        key(key, pitch) {
            const emit = (note) => {
                if (this.done)
                    return;
                // 同一个键的请求按顺序发出，不同键互不等待，避免松键抢在按键之前被处理。
                const seq = ++this.sequence;
                const request = (this.keyRequests.get(key) ?? Promise.resolve()).then(async () => {
                    if (!this.done)
                        await send({ action: "key", session: this.session, key, pitch: note, seq });
                }).catch(error => { console.warn(error); this.stop(); });
                this.keyRequests.set(key, request);
            };
            emit(pitch);
            return { release: () => emit(0) };
        }
        constructor(session, initial, end) {
            this.end = end;
            this.timer = 0;
            this.finishing = false;
            this.sequence = 0;
            this.keyRequests = new Map();
            this.seekId = 0;
            this.done = false;
            this.control = {};
            this.session = session;
            this.clock = new Timeline.PlaybackClock(initial, performance.now());
            if (!this.finishing)
                this.schedule();
        }
        get finished() { return this.done; }
        // 视觉时钟可能领先最后一个输出缓冲。等声卡确认结束再让页面停止或循环。
        read() { return this.done ? this.end : Math.min(this.end, this.clock.read(performance.now())); }
        mix(values) { this.control.mix = values; }
        gains(values) { this.control.gain = values; }
        seek(time) {
            this.clock = new Timeline.PlaybackClock(time, performance.now());
            this.control.seek = time;
            this.seekId++;
        }
        async poll() {
            if (this.done)
                return;
            const id = this.seekId;
            const changes = this.control;
            this.control = {};
            try {
                if (this.monitor)
                    changes.fx = this.monitor();
                const status = await send({ action: "poll", session: this.session, ...changes });
                if (this.done)
                    return;
                if (status.capture)
                    this.capture?.(status.capture);
                if (!status.running) {
                    this.done = true;
                    return;
                }
                if (id === this.seekId && changes.seek === undefined && status.position !== undefined)
                    this.clock.sync(status.position, performance.now());
                if (!this.finishing)
                    this.schedule();
            }
            catch (error) {
                if (this.done)
                    return;
                selector.value = "web";
                selector.title = "声卡连接中断，下次播放使用浏览器。" + String(error);
                console.warn(error);
                this.stop();
            }
        }
        stop() {
            if (this.done)
                return;
            this.done = true;
            clearTimeout(this.timer);
            void send({ action: "stop", session: this.session }).catch(console.warn);
        }
    }
    NativeAudio.Transport = Transport;
    function stop() {
        serial++;
        current?.stop();
        current = null;
    }
    NativeAudio.stop = stop;
    async function play(params, seconds) {
        if (!enabled())
            return null;
        stop();
        const id = serial;
        // 上一次启动尚在解码时，新请求先使它失效，避免旧响应打断新选段。
        const open = pending.then(async () => {
            if (id !== serial)
                return null;
            const result = await send({ ...params, action: "play" });
            if (!result.session)
                throw Error("无法打开声卡播放");
            const player = new Transport(result.session, result.position ?? 0, seconds);
            if (id !== serial) {
                player.stop();
                return null;
            }
            current = player;
            return player;
        });
        pending = open.then(() => { }, () => { });
        try {
            return await open;
        }
        catch (error) {
            if (id === serial) {
                selector.value = "web";
                selector.title = "原生播放失败，已回退浏览器。" + String(error);
                console.warn(selector.title);
            }
            return null;
        }
    }
    NativeAudio.play = play;
})(NativeAudio || (NativeAudio = {}));
