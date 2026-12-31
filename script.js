
"use strict";

// ========================================
// 1. 設定
// ========================================

const CONFIG = {
    // Weinberg法
    K: 0.49,
    minStepLength: 0.25,
    maxStepLength: 1.20,
    fallbackStepLength: 0.70,

    // 歩数検出（3Hzローパスフィルタ＋ピーク・谷＋ジャイロ除外）
    lowpassCutoffHz: 3.0,
    minStepAmplitude: 0.45,
    maxStepAmplitude: 8.0,
    minStepIntervalMs: 420,
    maxGyroDegPerSec: 35.0,

    // 音声案内
    wallWarningDistance: 1.0,
    wallResetDistance: 1.4,
    arrivalDistance: 1.0,
    distanceAnnouncementInterval: 1.0,

    maxStepSamples: 300
};


// ========================================
// 2. 地図設定
// ========================================

// 単位：m
// スタート地点 (0,0)
// 北方向：Yプラス
// 東方向：Xプラス

const WALLS = [
    // 左側の壁
    { x1: -1.5, y1: 0, x2: -1.5, y2: 8 },

    // 右側の壁
    { x1: 1.5, y1: 0, x2: 1.5, y2: 8 },

    // 奥の壁
    { x1: -1.5, y1: 8, x2: 1.5, y2: 8 }
];

// 通路中央の目的地
const TARGET = {
    x: 0,
    y: 7
};


// ========================================
// 3. 状態管理
// ========================================

const state = {
    running: false,
    startTime: 0,

    stepCount: 0,
    heading: 0,
    compassHeading: null,
    fusedHeading: null,
    lastGyroTime: 0,
    lastGyroBeta: 0,

    cameraStream: null,
    cameraTimer: null,
    cameraActive: false,
    cameraConfidence: 0,
    cameraState: "pdr_only",
    prevCamGray: null,
    prevCamPoints: [],
    lastCamTime: 0,
    camFlowHistory: [],
    cameraStraightLock: false,

    lastStepTime: 0,
    pendingStepTime: 0,
    walkingConfirmed: false,
    filteredMagnitude: null,
    lastMotionTime: 0,
    prevFiltered: null,
    prevPrevFiltered: null,
    prevFilteredTime: 0,
    currentValley: null,
    gyroSamples: [],

    samples: [],
    rows: [],

    x: 0,
    y: 0,

    totalDistance: 0,

    wallAlert: false,
    arrived: false,

    lastDistanceAnnouncement: null,

    speechQueue: [],
    speaking: false
};

const $ = id => document.getElementById(id);


// ========================================
// 4. 音声案内
// ========================================

function speakGuide(message) {

    if (!("speechSynthesis" in window)) {
        console.log("音声合成に対応していません");
        return;
    }

    state.speechQueue.push(message);

    playNextSpeech();
}

function playNextSpeech() {

    if (state.speaking) return;

    if (state.speechQueue.length === 0) return;

    const message = state.speechQueue.shift();

    const utterance =
        new SpeechSynthesisUtterance(message);

    utterance.lang = "ja-JP";
    utterance.rate = 0.9;
    utterance.pitch = 1;
    utterance.volume = 1;

    state.speaking = true;

    utterance.onend = function () {
        state.speaking = false;
        playNextSpeech();
    };

    utterance.onerror = function () {
        state.speaking = false;
        playNextSpeech();
    };

    window.speechSynthesis.speak(utterance);
}

function clearSpeech() {

    state.speechQueue = [];

    if ("speechSynthesis" in window) {
        window.speechSynthesis.cancel();
    }

    state.speaking = false;
}


// ========================================
// 5. センサー許可
// ========================================

async function requestSensorPermission() {

    try {

        if (
            typeof DeviceMotionEvent !== "undefined" &&
            typeof DeviceMotionEvent.requestPermission === "function"
        ) {

            const result =
                await DeviceMotionEvent.requestPermission();

            if (result !== "granted") return false;
        }

        if (
            typeof DeviceOrientationEvent !== "undefined" &&
            typeof DeviceOrientationEvent.requestPermission === "function"
        ) {

            const result =
                await DeviceOrientationEvent.requestPermission();

            if (result !== "granted") return false;
        }

        return true;

    } catch (error) {

        console.error(error);
        return false;
    }
}


// ========================================
// 6. 計測開始
// ========================================

async function startSensor() {

    if (state.running) return;

    const granted = await requestSensorPermission();

    if (!granted) {
        alert("センサーが許可されませんでした");
        return;
    }

    resetTrial(false);

    state.startTime = performance.now();
    state.running = true;

    window.addEventListener(
        "devicemotion",
        handleMotion,
        { passive: true }
    );

    window.addEventListener(
        "deviceorientation",
        handleOrientation,
        { passive: true }
    );

    $("startButton").disabled = true;
    $("stopButton").disabled = false;

    $("status").textContent = "計測中";

    await startCamera();

    speakGuide(
        "計測を開始します。周囲に注意して歩いてください。"
    );
}


// ========================================
// 7. 計測停止
// ========================================

function stopSensor() {

    if (!state.running) return;

    state.running = false;

    window.removeEventListener(
        "devicemotion",
        handleMotion
    );

    window.removeEventListener(
        "deviceorientation",
        handleOrientation
    );

    $("startButton").disabled = false;
    $("stopButton").disabled = true;

    stopCamera();

    $("status").textContent = "計測停止";
}


// ========================================
// 8. リセット
// ========================================

function resetTrial(clearQueue = true) {

    if (clearQueue) clearSpeech();

    state.stepCount = 0;
    state.heading = 0;
    state.compassHeading = null;
    state.fusedHeading = null;
    state.lastGyroTime = 0;
    state.lastGyroBeta = 0;
    state.cameraConfidence = 0;
    state.cameraState = "pdr_only";
    state.prevCamGray = null;
    state.prevCamPoints = [];
    state.lastCamTime = 0;
    state.camFlowHistory = [];
    state.cameraStraightLock = false;

    $("cameraStatus").textContent = "待機中";

    state.lastStepTime = 0;
    state.pendingStepTime = 0;
    state.walkingConfirmed = false;
    state.filteredMagnitude = null;
    state.lastMotionTime = 0;
    state.prevFiltered = null;
    state.prevPrevFiltered = null;
    state.prevFilteredTime = 0;
    state.currentValley = null;
    state.gyroSamples = [];

    state.samples = [];
    state.rows = [];

    state.x = 0;
    state.y = 0;

    state.totalDistance = 0;

    state.wallAlert = false;
    state.arrived = false;

    state.lastDistanceAnnouncement = null;

    $("heading").textContent = "未取得";
    $("magnitude").textContent = "--";
    $("stepCount").textContent = "0";
    $("lastStep").textContent = "--";

    $("posX").textContent = "0.00";
    $("posY").textContent = "0.00";

    $("targetDistance").textContent =
        calculateRouteDistance(0, 0).toFixed(2);

    $("wallDistance").textContent =
        nearestWallDistance(0, 0).toFixed(2);

    $("summary").textContent =
        "計測開始後に表示されます。";

    $("stepTable").replaceChildren();

    drawMap();
}


// ========================================
// 9. 方位取得
// ========================================

function handleOrientation(event) {

    let heading = null;

    if (
        typeof event.webkitCompassHeading === "number" &&
        Number.isFinite(event.webkitCompassHeading)
    ) {

        heading = event.webkitCompassHeading;

    } else if (
        typeof event.alpha === "number" &&
        Number.isFinite(event.alpha)
    ) {

        heading =
            (360 - event.alpha + 360) % 360;
    }

    if (heading === null) return;

    const comp = (heading + 360) % 360;
    state.compassHeading = comp;

    if (state.fusedHeading === null) {
        state.fusedHeading = comp;
        state.heading = comp;
        $("heading").textContent = state.heading.toFixed(1) + "°";
    }
}


// ========================================
// 10. 合成加速度
// ========================================

function getAccelerationMagnitude(event) {

    const acc = event.accelerationIncludingGravity;

    if (
        !acc ||
        !Number.isFinite(acc.x) ||
        !Number.isFinite(acc.y) ||
        !Number.isFinite(acc.z)
    ) {
        return null;
    }

    return Math.sqrt(
        acc.x * acc.x +
        acc.y * acc.y +
        acc.z * acc.z
    );
}


// ========================================
// 11. 歩数検出（3Hzローパス＋ピーク・谷＋ジャイロ除外）
// ========================================

function getGyroMagnitude(event) {

    const g = event.rotationRate;

    if (
        !g ||
        !Number.isFinite(g.alpha) ||
        !Number.isFinite(g.beta) ||
        !Number.isFinite(g.gamma)
    ) {
        return 0;
    }

    return Math.sqrt(
        g.alpha * g.alpha +
        g.beta * g.beta +
        g.gamma * g.gamma
    );
}

function getMedianGyro(now) {

    const recent = state.gyroSamples
        .filter(s => now - s.time <= 600)
        .map(s => s.value)
        .sort((a, b) => a - b);

    if (recent.length === 0) return 0;

    const mid = Math.floor(recent.length / 2);

    return recent.length % 2 === 1
        ? recent[mid]
        : (recent[mid - 1] + recent[mid]) / 2;
}

function handleMotion(event) {

    if (!state.running) return;

    const now = performance.now();

    const magnitude =
        getAccelerationMagnitude(event);

    if (magnitude === null) return;

    $("magnitude").textContent =
        magnitude.toFixed(3);

    // 1次ローパスフィルタ (3 Hz)
    let filtered = magnitude;

    if (state.filteredMagnitude !== null && state.lastMotionTime > 0) {
        const dt = Math.max(0.0001, (now - state.lastMotionTime) / 1000);
        const rc = 1 / (2 * Math.PI * CONFIG.lowpassCutoffHz);
        const alpha = dt / (rc + dt);
        filtered = state.filteredMagnitude + alpha * (magnitude - state.filteredMagnitude);
    }

    state.filteredMagnitude = filtered;
    state.lastMotionTime = now;

    // ジャイロ記録（直近0.6秒分を保持）
    state.gyroSamples.push({
        time: now,
        value: getGyroMagnitude(event)
    });

    // 相補フィルタによる方位の安定化（ジャイロbeta + コンパス、カメラ信頼度で重み調整）
    const g = event.rotationRate;
    if (g && Number.isFinite(g.beta)) {
        state.lastGyroBeta = g.beta;
    }
    if (g && Number.isFinite(g.beta) && state.lastGyroTime > 0 && state.fusedHeading !== null) {
        const dtGyro = Math.max(0.0001, (now - state.lastGyroTime) / 1000);
        const pred = state.fusedHeading - g.beta * dtGyro;
        const conf = state.cameraActive ? state.cameraConfidence : 0;
        let alpha = 0.50 + 0.35 * Math.max(0, Math.min(1, conf));
        if (state.cameraActive && state.cameraStraightLock) {
            alpha = 0.95;
        }
        if (state.compassHeading !== null) {
            const diff = ((state.compassHeading - pred + 540) % 360) - 180;
            state.fusedHeading = (pred + (1 - alpha) * diff + 360) % 360;
        } else {
            state.fusedHeading = (pred + 360) % 360;
        }
        state.heading = state.fusedHeading;
        $("heading").textContent = state.heading.toFixed(1) + "°";
    }
    state.lastGyroTime = now;

    while (
        state.gyroSamples.length > 0 &&
        now - state.gyroSamples[0].time > 600
    ) {
        state.gyroSamples.shift();
    }

    state.samples.push({
        time: now,
        magnitude: filtered
    });

    while (
        state.samples.length >
        CONFIG.maxStepSamples
    ) {
        state.samples.shift();
    }

    // 3点比較によるピーク・谷検出
    if (
        state.prevPrevFiltered !== null &&
        state.prevFiltered !== null
    ) {
        const a = state.prevPrevFiltered;
        const b = state.prevFiltered;
        const c = filtered;
        const peakTime = state.prevFilteredTime;

        // 谷（バレー）の更新
        if (b <= a && b < c) {
            if (state.currentValley === null || b < state.currentValley) {
                state.currentValley = b;
            }
        }

        // 山（ピーク）の検出と歩行判定
        if (b >= a && b > c && state.currentValley !== null) {
            const amp = b - state.currentValley;
            const dtMs = state.lastStepTime > 0
                ? (peakTime - state.lastStepTime)
                : CONFIG.minStepIntervalMs;
            const medGyro = getMedianGyro(peakTime);

            if (
                amp >= CONFIG.minStepAmplitude &&
                amp <= CONFIG.maxStepAmplitude &&
                dtMs >= CONFIG.minStepIntervalMs &&
                medGyro <= CONFIG.maxGyroDegPerSec
            ) {
                // カメラの信頼度が高く、かつ静止判定のときは誤検出として除外
                if (
                    state.cameraActive &&
                    state.cameraConfidence >= 0.4 &&
                    state.cameraState === "stationary"
                ) {
                    state.currentValley = null;
                } else {
                    // 連続歩行判定（2歩ルール：1.6秒以上空いたら歩行開始待ちに戻す）
                    const refTime = state.walkingConfirmed ? state.lastStepTime : state.pendingStepTime;
                    if (refTime > 0 && peakTime - refTime > 1600) {
                        state.walkingConfirmed = false;
                        state.pendingStepTime = 0;
                    }

                    if (!state.walkingConfirmed) {
                        if (state.pendingStepTime === 0) {
                            state.pendingStepTime = peakTime;
                            state.currentValley = null;
                        } else {
                            // 2歩目が1.6秒以内に来たら歩行開始と確定し、1歩目と2歩目を登録
                            state.walkingConfirmed = true;
                            const firstStepTime = state.pendingStepTime;
                            state.pendingStepTime = 0;
                            const prevBeforeFirst = state.lastStepTime;
                            state.lastStepTime = firstStepTime;
                            registerStep(firstStepTime, prevBeforeFirst);
                            state.lastStepTime = peakTime;
                            registerStep(peakTime, firstStepTime);
                            state.currentValley = null;
                        }
                    } else {
                        const previousStepTime = state.lastStepTime;
                        state.lastStepTime = peakTime;
                        state.currentValley = null;

                        registerStep(peakTime, previousStepTime);
                    }
                }
            }
        }
    }

    state.prevPrevFiltered = state.prevFiltered;
    state.prevFiltered = filtered;
    state.prevFilteredTime = now;
}


// ========================================
// 12. Weinberg法
// ========================================

// L = K × A^(1/4)
// A = 最大加速度 - 最小加速度

function estimateStepLength(
    stepTime,
    previousStepTime
) {

    const startTime =
        previousStepTime > 0
            ? previousStepTime
            : stepTime - 500;

    const values = state.samples
        .filter(sample =>
            sample.time >= startTime &&
            sample.time <= stepTime
        )
        .map(sample => sample.magnitude);

    if (values.length < 3) {

        return {
            amplitude: 0,
            length: CONFIG.fallbackStepLength
        };
    }

    const maxValue = Math.max(...values);
    const minValue = Math.min(...values);

    const amplitude = maxValue - minValue;

    const rawLength =
        CONFIG.K *
        Math.pow(Math.max(amplitude, 0.01), 0.25);

    const length = Math.max(
        CONFIG.minStepLength,
        Math.min(CONFIG.maxStepLength, rawLength)
    );

    return {
        amplitude: amplitude,
        length: length
    };
}


// ========================================
// 13. 中央ルートの距離計算
// ========================================

function calculateRouteDistance(x, y) {

    // 現在位置から通路中央まで
    const horizontalDistance =
        Math.abs(x - TARGET.x);

    // 通路中央から目的地まで
    const verticalDistance =
        Math.abs(TARGET.y - y);

    return horizontalDistance + verticalDistance;
}


// ========================================
// 14. 歩数確定・位置更新
// ========================================

function registerStep(time, previousTime) {

    state.stepCount++;

    const result =
        estimateStepLength(time, previousTime);

    const stepLength = result.length;

    const rad =
        state.heading * Math.PI / 180;

    // 位置更新
    state.x += stepLength * Math.sin(rad);
    state.y += stepLength * Math.cos(rad);

    state.totalDistance += stepLength;

    // 中央ルートの残り距離
    const targetDistance =
        calculateRouteDistance(state.x, state.y);

    const wallDistance =
        nearestWallDistance(state.x, state.y);

    // 画面表示
    $("stepCount").textContent =
        String(state.stepCount);

    $("lastStep").textContent =
        stepLength.toFixed(3) + " m";

    $("posX").textContent =
        state.x.toFixed(2);

    $("posY").textContent =
        state.y.toFixed(2);

    $("targetDistance").textContent =
        targetDistance.toFixed(2);

    $("wallDistance").textContent =
        wallDistance.toFixed(2);

    // CSV記録
    const row = {
        step: state.stepCount,
        time: (time - state.startTime) / 1000,
        amplitude: result.amplitude,
        length: stepLength,
        total: state.totalDistance,
        x: state.x,
        y: state.y,
        heading: state.heading,
        routeDistance: targetDistance
    };

    state.rows.push(row);

    addTableRow(row);

    // 音声案内
    checkWall(wallDistance);
    checkDestination(targetDistance);

    // 地図更新
    drawMap();
}


// ========================================
// 15. 壁までの距離
// ========================================

function distanceToSegment(
    px, py,
    x1, y1,
    x2, y2
) {

    const dx = x2 - x1;
    const dy = y2 - y1;

    const denominator =
        dx * dx + dy * dy;

    if (denominator === 0) {
        return Math.hypot(px - x1, py - y1);
    }

    let t =
        ((px - x1) * dx +
         (py - y1) * dy) / denominator;

    t = Math.max(0, Math.min(1, t));

    const nearestX = x1 + t * dx;
    const nearestY = y1 + t * dy;

    return Math.hypot(
        px - nearestX,
        py - nearestY
    );
}


function nearestWallDistance(x, y) {

    let minimum = Infinity;

    for (const wall of WALLS) {

        const distance = distanceToSegment(
            x, y,
            wall.x1, wall.y1,
            wall.x2, wall.y2
        );

        minimum = Math.min(minimum, distance);
    }

    return minimum;
}


// ========================================
// 16. 壁への接近音声
// ========================================

function checkWall(distance) {

    if (
        distance <= CONFIG.wallWarningDistance &&
        !state.wallAlert
    ) {

        speakGuide(
            "壁に近づいています。注意してください。"
        );

        state.wallAlert = true;

    } else if (
        distance >= CONFIG.wallResetDistance
    ) {

        state.wallAlert = false;
    }
}


// ========================================
// 17. 目的地までの距離・到着
// ========================================

function checkDestination(distance) {

    if (distance <= CONFIG.arrivalDistance) {

        if (!state.arrived) {

            speakGuide(
                "目的地に到着しました。"
            );

            state.arrived = true;

            $("status").textContent =
                "目的地に到着しました";
        }

        return;
    }

    if (state.arrived) return;

    const interval =
        CONFIG.distanceAnnouncementInterval;

    const nextDistance =
        Math.ceil(distance / interval) * interval;

    if (
        state.lastDistanceAnnouncement === null ||
        nextDistance < state.lastDistanceAnnouncement
    ) {

        state.lastDistanceAnnouncement =
            nextDistance;

        speakGuide(
            "目的地まで、あと約" +
            nextDistance +
            "メートルです。"
        );
    }
}


// ========================================
// 18. 表への記録
// ========================================

function addTableRow(row) {

    const tr = document.createElement("tr");

    const values = [
        row.step,
        row.time.toFixed(2),
        row.amplitude.toFixed(3),
        row.length.toFixed(3),
        row.total.toFixed(2),
        row.x.toFixed(2),
        row.y.toFixed(2),
        row.heading.toFixed(1)
    ];

    values.forEach(value => {

        const td = document.createElement("td");

        td.textContent = String(value);

        tr.appendChild(td);
    });

    $("stepTable").appendChild(tr);
}


// ========================================
// 19. 地図描画
// ========================================

function drawMap() {

    const canvas = $("map");
    const ctx = canvas.getContext("2d");

    const width = canvas.width;
    const height = canvas.height;

    const padding = 55;

    ctx.clearRect(0, 0, width, height);

    ctx.fillStyle = "white";
    ctx.fillRect(0, 0, width, height);

    const xs = [
        0, TARGET.x, state.x,
        ...WALLS.flatMap(w => [w.x1, w.x2]),
        ...state.rows.map(r => r.x)
    ];

    const ys = [
        0, TARGET.y, state.y,
        ...WALLS.flatMap(w => [w.y1, w.y2]),
        ...state.rows.map(r => r.y)
    ];

    const minX = Math.min(...xs) - 1;
    const maxX = Math.max(...xs) + 1;

    const minY = Math.min(...ys) - 1;
    const maxY = Math.max(...ys) + 1;

    const scale = Math.min(
        (width - padding * 2) / (maxX - minX),
        (height - padding * 2) / (maxY - minY)
    );

    function toCanvas(x, y) {

        return {
            x: padding + (x - minX) * scale,
            y: height - padding - (y - minY) * scale
        };
    }

    // グリッド
    ctx.strokeStyle = "#eeeeee";
    ctx.lineWidth = 1;

    for (let x = 0; x < width; x += 50) {
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, height);
        ctx.stroke();
    }

    for (let y = 0; y < height; y += 50) {
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(width, y);
        ctx.stroke();
    }

    // 壁
    ctx.strokeStyle = "black";
    ctx.lineWidth = 5;
    ctx.lineCap = "round";

    WALLS.forEach(wall => {

        const a = toCanvas(wall.x1, wall.y1);
        const b = toCanvas(wall.x2, wall.y2);

        ctx.beginPath();
        ctx.moveTo(a.x, a.y);
        ctx.lineTo(b.x, b.y);
        ctx.stroke();
    });

    // 中央ルート
    const routeStart = toCanvas(0, 0);
    const routeEnd = toCanvas(0, TARGET.y);

    ctx.strokeStyle = "#16A34A";
    ctx.lineWidth = 2;
    ctx.setLineDash([8, 6]);

    ctx.beginPath();
    ctx.moveTo(routeStart.x, routeStart.y);
    ctx.lineTo(routeEnd.x, routeEnd.y);
    ctx.stroke();

    ctx.setLineDash([]);

    // 歩行軌跡
    if (state.rows.length > 0) {

        ctx.strokeStyle = "#d62728";
        ctx.lineWidth = 3;

        ctx.beginPath();

        const start = toCanvas(0, 0);

        ctx.moveTo(start.x, start.y);

        state.rows.forEach(row => {

            const point = toCanvas(row.x, row.y);

            ctx.lineTo(point.x, point.y);
        });

        ctx.stroke();
    }

    // マーカー
    function drawPoint(x, y, color, label) {

        const p = toCanvas(x, y);

        ctx.fillStyle = color;

        ctx.beginPath();
        ctx.arc(p.x, p.y, 8, 0, Math.PI * 2);
        ctx.fill();

        ctx.fillStyle = "black";

        ctx.fillText(
            label,
            p.x + 10,
            p.y - 8
        );
    }

    drawPoint(0, 0, "green", "START");

    drawPoint(
        TARGET.x,
        TARGET.y,
        "blue",
        "GOAL"
    );

    drawPoint(
        state.x,
        state.y,
        "red",
        "NOW"
    );
}


// ========================================
// 20. CSV保存
// ========================================

function csvEscape(value) {

    const text = String(value ?? "");

    if (/[",\r\n]/.test(text)) {

        return '"' +
            text.replace(/"/g, '""') +
            '"';
    }

    return text;
}


function saveTrial() {

    if (state.rows.length === 0) {

        alert("保存できるデータがありません。");

        return;
    }

    const actual =
        Number($("actualDistance").value);

    const lines = [

        [
            "歩数",
            "経過時間_s",
            "加速度振幅_mps2",
            "推定歩幅_m",
            "累積距離_m",
            "X_m",
            "Y_m",
            "方位_deg",
            "中央ルート残距離_m"
        ]
    ];

    state.rows.forEach(row => {

        lines.push([

            row.step,
            row.time.toFixed(3),
            row.amplitude.toFixed(5),
            row.length.toFixed(4),
            row.total.toFixed(4),
            row.x.toFixed(4),
            row.y.toFixed(4),
            row.heading.toFixed(2),
            row.routeDistance.toFixed(4)
        ]);
    });

    lines.push([]);

    lines.push([
        "歩幅推定方式",
        "Weinberg型"
    ]);

    lines.push([
        "係数K",
        CONFIG.K
    ]);

    lines.push([
        "推定累積歩行距離_m",
        state.totalDistance.toFixed(4)
    ]);

    if (Number.isFinite(actual) && actual > 0) {

        lines.push([
            "実測距離_m",
            actual.toFixed(4)
        ]);

        lines.push([
            "歩行距離の絶対誤差_m",
            Math.abs(
                state.totalDistance - actual
            ).toFixed(4)
        ]);
    }

    const csv =
        "\uFEFF" +
        lines.map(row =>
            row.map(csvEscape).join(",")
        ).join("\r\n");

    const blob = new Blob(
        [csv],
        { type: "text/csv;charset=utf-8" }
    );

    const url = URL.createObjectURL(blob);

    const link = document.createElement("a");

    link.href = url;
    link.download = "pdr_navigation_trial.csv";

    document.body.appendChild(link);

    link.click();

    link.remove();

    setTimeout(() => {
        URL.revokeObjectURL(url);
    }, 1000);
}


// ========================================
// 21. ボタン設定・初期表示
// ========================================

$("startButton").addEventListener(
    "click",
    startSensor
);

$("stopButton").addEventListener(
    "click",
    stopSensor
);

$("resetButton").addEventListener(
    "click",
    () => {

        stopSensor();

        resetTrial(true);

        $("status").textContent = "リセットしました";
    }
);

$("saveButton").addEventListener(
    "click",
    saveTrial
);

// Kの値
$("kValue").textContent = CONFIG.K;

// 初期距離
$("targetDistance").textContent =
    calculateRouteDistance(0, 0).toFixed(2);

$("wallDistance").textContent =
    nearestWallDistance(0, 0).toFixed(2);

drawMap();


// ========================================
// 22. カメラ特徴点追跡・回転除去（軽量版）
// ========================================

async function startCamera() {

    const video = $("camVideo");
    if (!video || !navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        state.cameraActive = false;
        $("cameraStatus").textContent = "PDRのみ";
        return;
    }

    try {
        const stream = await navigator.mediaDevices.getUserMedia({
            video: {
                facingMode: { ideal: "environment" },
                width: { ideal: 320 },
                height: { ideal: 240 },
                frameRate: { ideal: 15 }
            },
            audio: false
        });

        state.cameraStream = stream;
        video.srcObject = stream;
        await video.play();

        state.cameraActive = true;
        state.prevCamGray = null;
        state.prevCamPoints = [];
        state.lastCamTime = performance.now();

        if (state.cameraTimer) clearInterval(state.cameraTimer);
        state.cameraTimer = setInterval(processCameraFrame, 66);
        $("cameraStatus").textContent = "起動中";

    } catch (err) {
        console.warn("Camera unavailable, fallback to PDR only:", err);
        state.cameraActive = false;
        $("cameraStatus").textContent = "PDRのみ";
    }
}

function stopCamera() {

    if (state.cameraTimer) {
        clearInterval(state.cameraTimer);
        state.cameraTimer = null;
    }

    if (state.cameraStream) {
        state.cameraStream.getTracks().forEach(t => t.stop());
        state.cameraStream = null;
    }

    state.cameraActive = false;
}

function extractGridCorners(gray, w, h) {
    const pts = [];
    const cols = 6;
    const rows = 4;
    const cellW = Math.floor(w / cols);
    const cellH = Math.floor(h / rows);
    const margin = 8;

    for (let gy = 0; gy < rows; gy++) {
        for (let gx = 0; gx < cols; gx++) {
            let bestScore = 0;
            let bestX = -1;
            let bestY = -1;

            const x0 = Math.max(margin, gx * cellW + 2);
            const x1 = Math.min(w - margin, (gx + 1) * cellW - 2);
            const y0 = Math.max(margin, gy * cellH + 2);
            const y1 = Math.min(h - margin, (gy + 1) * cellH - 2);

            for (let y = y0; y < y1; y += 2) {
                for (let x = x0; x < x1; x += 2) {
                    const idx = y * w + x;
                    const ix = Math.abs(gray[idx + 1] - gray[idx - 1]);
                    const iy = Math.abs(gray[idx + w] - gray[idx - w]);
                    const score = Math.min(ix, iy);
                    if (score > bestScore) {
                        bestScore = score;
                        bestX = x;
                        bestY = y;
                    }
                }
            }

            if (bestScore >= 12 && bestX >= 0) {
                pts.push({ x: bestX, y: bestY });
            }
        }
    }
    return pts;
}

function processCameraFrame() {

    if (!state.running || !state.cameraActive) return;

    const video = $("camVideo");
    const canvas = $("camCanvas");
    if (!video || !canvas || video.readyState < 2) return;

    const w = canvas.width;
    const h = canvas.height;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });

    ctx.drawImage(video, 0, 0, w, h);
    const imgData = ctx.getImageData(0, 0, w, h).data;

    const gray = new Uint8Array(w * h);
    for (let i = 0, p = 0; i < imgData.length; i += 4, p++) {
        gray[p] = (imgData[i] * 77 + imgData[i + 1] * 150 + imgData[i + 2] * 29) >> 8;
    }

    const now = performance.now();
    const dtSec = Math.max(0.01, (now - state.lastCamTime) / 1000);
    state.lastCamTime = now;

    if (!state.prevCamGray || state.prevCamPoints.length < 8) {
        state.prevCamGray = gray;
        state.prevCamPoints = extractGridCorners(gray, w, h);
        return;
    }

    const prev = state.prevCamGray;
    const trackedPts = [];
    const dxs = [];
    const dys = [];
    const patchR = 3;
    const searchR = 7;

    for (const pt of state.prevCamPoints) {
        let bestSad = Infinity;
        let bestDx = 0;
        let bestDy = 0;

        for (let sy = -searchR; sy <= searchR; sy++) {
            for (let sx = -searchR; sx <= searchR; sx++) {
                const nx = pt.x + sx;
                const ny = pt.y + sy;
                if (nx < patchR || nx >= w - patchR || ny < patchR || ny >= h - patchR) continue;

                let sad = 0;
                for (let py = -patchR; py <= patchR; py++) {
                    const pRow = (pt.y + py) * w + pt.x;
                    const cRow = (ny + py) * w + nx;
                    for (let px = -patchR; px <= patchR; px++) {
                        sad += Math.abs(prev[pRow + px] - gray[cRow + px]);
                    }
                }
                if (sad < bestSad) {
                    bestSad = sad;
                    bestDx = sx;
                    bestDy = sy;
                }
            }
        }

        if (bestSad < 49 * 25) {
            const nx = pt.x + bestDx;
            const ny = pt.y + bestDy;
            trackedPts.push({ x: nx, y: ny });
            dxs.push(bestDx);
            dys.push(bestDy);

            ctx.strokeStyle = "#ef4444";
            ctx.lineWidth = 1.5;
            ctx.beginPath();
            ctx.moveTo(pt.x, pt.y);
            ctx.lineTo(nx, ny);
            ctx.stroke();

            ctx.fillStyle = "#22c55e";
            ctx.beginPath();
            ctx.arc(nx, ny, 2.5, 0, Math.PI * 2);
            ctx.fill();
        }
    }

    const detected = state.prevCamPoints.length;
    const tracked = trackedPts.length;
    const succRate = detected > 0 ? tracked / detected : 0;

    let conf = 0;
    let camState = "low_conf";

    if (tracked >= 4) {
        dxs.sort((a, b) => a - b);
        dys.sort((a, b) => a - b);
        const mid = Math.floor(tracked / 2);
        const medDx = dxs[mid];
        const medDy = dys[mid];

        // ばらつき（簡易標準偏差）
        let varSum = 0;
        for (let i = 0; i < tracked; i++) {
            const ex = dxs[i] - medDx;
            const ey = dys[i] - medDy;
            varSum += ex * ex + ey * ey;
        }
        const flowStd = Math.sqrt(varSum / tracked);
        const stability = 1 / (1 + flowStd / 3.0);
        conf = succRate * stability;

        // ジャイロによる回転除去（160px幅, 水平画角65°換算）
        const fPx = w / (2 * Math.tan((65 * Math.PI / 180) / 2));
        const rotDx = fPx * (state.lastGyroBeta * Math.PI / 180) * dtSec;
        const transDx = medDx - rotDx;
        const transMag = Math.hypot(transDx, medDy);

        // 直近0.6秒の移動履歴で「往復揺れ（行ったり来たり）」を判定
        state.camFlowHistory.push({ time: now, dx: transDx, dy: medDy, mag: transMag });
        while (state.camFlowHistory.length > 0 && now - state.camFlowHistory[0].time > 600) {
            state.camFlowHistory.shift();
        }
        let sumDx = 0, sumDy = 0, sumMag = 0;
        for (const f of state.camFlowHistory) {
            sumDx += f.dx;
            sumDy += f.dy;
            sumMag += f.mag;
        }
        const nHist = state.camFlowHistory.length;
        const netMag = nHist > 0 ? Math.hypot(sumDx, sumDy) / nHist : transMag;
        const avgMag = nHist > 0 ? sumMag / nHist : transMag;
        const isOscillating = nHist >= 4 && avgMag > 0.5 && netMag < avgMag * 0.35;

        if (Math.abs(state.lastGyroBeta) > 35) {
            camState = "turning";
            state.cameraStraightLock = false;
        } else if (transMag < 0.7 || isOscillating) {
            camState = "stationary";
            state.cameraStraightLock = false;
        } else {
            camState = "moving";
            state.cameraStraightLock = conf >= 0.45 && Math.abs(transDx) < 1.0 && Math.abs(state.lastGyroBeta) < 8;
        }
    } else {
        state.cameraStraightLock = false;
    }

    state.cameraConfidence = conf;
    state.cameraState = camState;

    const labelMap = {
        moving: "移動",
        stationary: "静止",
        turning: "回転",
        low_conf: "低信頼"
    };
    $("cameraStatus").textContent =
        (labelMap[camState] || camState) + " (" + Math.round(conf * 100) + "%)";

    state.prevCamGray = gray;
    state.prevCamPoints = trackedPts.length >= 10 ? trackedPts : extractGridCorners(gray, w, h);
}
