using SecuGen.FDxSDKPro.Windows;
using System;
using System.Security.Cryptography;
using System.Threading;
using System.Threading.Tasks;

namespace SecuGenScannerServiceNew.Services
{
    public sealed class FingerprintSdkService : IDisposable
    {
        private readonly object _sync = new();
        private SGFingerPrintManager? _fpm;

        private bool _initialized;
        private bool _deviceOpened;

        private int _imageWidth;
        private int _imageHeight;
        private int _imageDpi;

        // Auto-capture
        private CancellationTokenSource? _autoCts;
        private Task? _autoTask;
        private volatile bool _autoRunning;

        // Latest capture (single-slot)
        private CaptureResult? _latest;

        // ---- Option B: Health/Watchdog state ----
        private DateTimeOffset? _lastCaptureUtc;
        private DateTimeOffset? _lastAutoOkUtc;
        private DateTimeOffset? _lastAutoErrorUtc;
        private string? _lastAutoError;
        private string? _lastInitError;
        private int _consecutiveAutoErrors;
        private int _autoLoopIteration;

        public bool IsReady => _initialized && _deviceOpened && _fpm != null;
        public bool IsAutoRunning => _autoRunning;

        public int ImageWidth => _imageWidth;
        public int ImageHeight => _imageHeight;
        public int ImageDpi => _imageDpi;

        public DateTimeOffset? LastCaptureUtc { get { lock (_sync) return _lastCaptureUtc; } }
        public DateTimeOffset? LastAutoOkUtc { get { lock (_sync) return _lastAutoOkUtc; } }
        public DateTimeOffset? LastAutoErrorUtc { get { lock (_sync) return _lastAutoErrorUtc; } }
        public string? LastAutoError { get { lock (_sync) return _lastAutoError; } }
        public string? LastInitError { get { lock (_sync) return _lastInitError; } }
        public int ConsecutiveAutoErrors { get { lock (_sync) return _consecutiveAutoErrors; } }

        // NOTE: Expose latest ONLY for debug; production flow should use TryTakeLatest
        public CaptureResult? Latest
        {
            get { lock (_sync) return _latest; }
        }

        public void Initialize()
        {
            lock (_sync)
            {
                try
                {
                    if (_initialized && _deviceOpened)
                        return;

                    _lastInitError = null;

                    _fpm ??= new SGFingerPrintManager();

                    int enumErr = _fpm.EnumerateDevice();
                    if (enumErr != (int)SGFPMError.ERROR_NONE)
                        throw new InvalidOperationException($"EnumerateDevice failed: {enumErr}");

                    if (_fpm.NumberOfDevice <= 0)
                        throw new InvalidOperationException("No SecuGen device detected. Check USB + driver + x64 DLLs.");

                    int initErr = _fpm.Init(SGFPMDeviceName.DEV_AUTO);
                    if (initErr != (int)SGFPMError.ERROR_NONE)
                        throw new InvalidOperationException($"Init failed: {initErr}");

                    int openErr = _fpm.OpenDevice((int)SGFPMPortAddr.USB_AUTO_DETECT);
                    if (openErr != (int)SGFPMError.ERROR_NONE)
                        throw new InvalidOperationException($"OpenDevice failed: {openErr}");

                    _deviceOpened = true;
                    _initialized = true;

                    LoadDeviceInfo_NoLock();
                }
                catch (Exception ex)
                {
                    _lastInitError = ex.Message;
                    // Keep service alive; watchdog/health will reflect failure.
                }
            }
        }

        public CaptureResult CaptureTemplateOnce(int timeoutMs = 10000, int qualityTarget = 50)
        {
            lock (_sync)
            {
                EnsureReady_NoLock();

                var image = new byte[_imageWidth * _imageHeight];

                int imgErr = CaptureImage_NoLock(image, timeoutMs, qualityTarget);
                if (imgErr != (int)SGFPMError.ERROR_NONE)
                    throw new InvalidOperationException($"GetImage/GetImageEx failed: {imgErr}");

                int quality = 0;
                int qErr = _fpm!.GetImageQuality(_imageWidth, _imageHeight, image, ref quality);
                if (qErr != (int)SGFPMError.ERROR_NONE)
                    throw new InvalidOperationException($"GetImageQuality failed: {qErr}");

                int maxTemplateSize = 0;
                int mtsErr = _fpm.GetMaxTemplateSize(ref maxTemplateSize);
                if (mtsErr != (int)SGFPMError.ERROR_NONE || maxTemplateSize <= 0)
                    throw new InvalidOperationException($"GetMaxTemplateSize failed: {mtsErr}");

                var template = new byte[maxTemplateSize];

                var fingerInfo = new SGFPMFingerInfo
                {
                    FingerNumber = (SGFPMFingerPosition)0,
                    ImageQuality = (short)Math.Clamp(qualityTarget, 1, 100),
                    ImpressionType = 0
                };

                int tErr = _fpm.CreateTemplate(fingerInfo, image, template);
                if (tErr != (int)SGFPMError.ERROR_NONE)
                    throw new InvalidOperationException($"CreateTemplate failed: {tErr}");

                // Trim trailing zeros
                int templateSize = template.Length;
                while (templateSize > 0 && template[templateSize - 1] == 0) templateSize--;
                if (templateSize <= 0)
                    throw new InvalidOperationException("Template size is 0 after trimming.");

                var finalTemplate = new byte[templateSize];
                Array.Copy(template, finalTemplate, templateSize);

                var result = new CaptureResult(
                    Image: image,
                    Template: finalTemplate,
                    Quality: quality,
                    Width: _imageWidth,
                    Height: _imageHeight,
                    Dpi: _imageDpi,
                    CapturedAtUtc: DateTimeOffset.UtcNow
                );

                _latest = result;
                _lastCaptureUtc = result.CapturedAtUtc;

                return result;
            }
        }

        /// <summary>
        /// Returns the latest capture AND CLEARS it (single-use).
        /// </summary>
        public bool TryTakeLatest(out CaptureResult? capture)
        {
            lock (_sync)
            {
                capture = _latest;
                _latest = null;
                return capture != null;
            }
        }

        /// <summary>
        /// Optional helper: wait up to waitMs for a capture to arrive, then take+clear it.
        /// </summary>
        public async Task<CaptureResult?> WaitAndTakeLatestAsync(int waitMs, int pollMs, CancellationToken ct)
        {
            var start = Environment.TickCount;

            while (!ct.IsCancellationRequested)
            {
                if (TryTakeLatest(out var cap) && cap != null)
                    return cap;

                if (Environment.TickCount - start >= waitMs)
                    return null;

                await Task.Delay(pollMs, ct);
            }

            return null;
        }

        /// <summary>
        /// Option B: Duty-cycle autoscan + self-heal.
        /// activeWindowMs: do work for this long, then restWindowMs sleep.
        /// If consecutive errors exceed threshold OR periodic recycle, we restart device handle.
        /// </summary>
        public void StartAutoCapture(
            int intervalMs = 250,
            int timeoutMs = 10000,
            int qualityTarget = 50,
            int activeWindowMs = 12000,
            int restWindowMs = 1500,
            int maxConsecutiveErrorsBeforeRestart = 6,
            int recycleEveryIterations = 200
        )
        {
            lock (_sync)
            {
                EnsureReady_NoLock();

                if (_autoRunning)
                    return;

                _autoCts = new CancellationTokenSource();
                var token = _autoCts.Token;

                _autoRunning = true;

                _autoTask = Task.Run(async () =>
                {
                    byte[]? lastHash = null;
                    var windowStart = Environment.TickCount;

                    while (!token.IsCancellationRequested)
                    {
                        // ---- Duty-cycle rest window ----
                        var windowElapsed = Environment.TickCount - windowStart;
                        if (windowElapsed >= activeWindowMs)
                        {
                            try { await Task.Delay(restWindowMs, token); } catch { }
                            windowStart = Environment.TickCount;
                        }

                        try
                        {
                            CaptureResult capture;

                            // CaptureTemplateOnce uses lock internally; do NOT hold lock around the loop.
                            capture = CaptureTemplateOnce(timeoutMs, qualityTarget);

                            var hash = SHA256.HashData(capture.Template);
                            if (lastHash == null || !CryptographicOperations.FixedTimeEquals(lastHash, hash))
                            {
                                lastHash = hash;
                                lock (_sync)
                                {
                                    _latest = capture;
                                    _lastAutoOkUtc = DateTimeOffset.UtcNow;
                                    _consecutiveAutoErrors = 0;
                                    _lastAutoError = null;
                                    _lastAutoErrorUtc = null;
                                }
                            }
                            else
                            {
                                lock (_sync)
                                {
                                    _lastAutoOkUtc = DateTimeOffset.UtcNow;
                                    _consecutiveAutoErrors = 0;
                                    _lastAutoError = null;
                                    _lastAutoErrorUtc = null;
                                }
                            }

                            // periodic recycle: prevents long-running “stuck” state
                            lock (_sync)
                            {
                                _autoLoopIteration++;
                                if (recycleEveryIterations > 0 && (_autoLoopIteration % recycleEveryIterations) == 0)
                                {
                                    // Recycle device handle (fast)
                                    RestartDevice_NoLock("periodic_recycle");
                                }
                            }

                            await Task.Delay(intervalMs, token);
                        }
                        catch (Exception ex)
                        {
                            bool shouldRestart = false;

                            lock (_sync)
                            {
                                _consecutiveAutoErrors++;
                                _lastAutoError = ex.Message;
                                _lastAutoErrorUtc = DateTimeOffset.UtcNow;

                                if (_consecutiveAutoErrors >= maxConsecutiveErrorsBeforeRestart)
                                    shouldRestart = true;
                            }

                            if (shouldRestart)
                            {
                                lock (_sync)
                                {
                                    RestartDevice_NoLock("consecutive_errors");
                                    _consecutiveAutoErrors = 0;
                                }
                            }

                            try { await Task.Delay(250, token); } catch { }
                        }
                    }
                }, token);
            }
        }

        public void StopAutoCapture()
        {
            CancellationTokenSource? cts;
            Task? task;

            lock (_sync)
            {
                if (!_autoRunning)
                    return;

                _autoRunning = false;

                cts = _autoCts;
                task = _autoTask;

                _autoCts = null;
                _autoTask = null;
            }

            try { cts?.Cancel(); } catch { }

            // best-effort wait (don’t hang shutdown)
            try { task?.Wait(1500); } catch { }
        }

        public (bool matched, int score) Verify(byte[] storedTemplate, byte[] liveTemplate, SGFPMSecurityLevel level)
        {
            if (storedTemplate == null || storedTemplate.Length == 0)
                throw new ArgumentException("storedTemplate is empty", nameof(storedTemplate));
            if (liveTemplate == null || liveTemplate.Length == 0)
                throw new ArgumentException("liveTemplate is empty", nameof(liveTemplate));

            lock (_sync)
            {
                EnsureReady_NoLock();

                bool matched = false;
                int mErr = _fpm!.MatchTemplate(storedTemplate, liveTemplate, level, ref matched);
                if (mErr != (int)SGFPMError.ERROR_NONE)
                    throw new InvalidOperationException($"MatchTemplate failed: {mErr}");

                int score = 0;
                int sErr = _fpm.GetMatchingScore(storedTemplate, liveTemplate, ref score);
                if (sErr != (int)SGFPMError.ERROR_NONE)
                    throw new InvalidOperationException($"GetMatchingScore failed: {sErr}");

                return (matched, score);
            }
        }

        public void Close()
        {
            lock (_sync)
            {
                StopAutoCapture();

                if (_fpm != null && _deviceOpened)
                {
                    try { _fpm.CloseDevice(); } catch { }
                    _deviceOpened = false;
                }
            }
        }

        /// <summary>
        /// Watchdog can call this: recycles handle + re-reads device info.
        /// Safe to call even if device is in a bad state.
        /// </summary>
        public bool RestartDevice(string reason)
        {
            lock (_sync)
            {
                return RestartDevice_NoLock(reason);
            }
        }

        private bool RestartDevice_NoLock(string reason)
        {
            try
            {
                // stop auto first to avoid SDK calls during close/open
                // (but keep _autoRunning state; watchdog may restart while autoscan is on)
                // We only stop the loop if currently running, then caller can start again if desired.
                // NOTE: StopAutoCapture() grabs lock, so do inline minimal.
            }
            catch { }

            try
            {
                // Close device if open
                if (_fpm != null && _deviceOpened)
                {
                    try { _fpm.CloseDevice(); } catch { }
                    _deviceOpened = false;
                }

                // Dispose old instance (defensive)
                try { _fpm?.Dispose(); } catch { }
                _fpm = null;
                _initialized = false;

                // Re-init
                _fpm = new SGFingerPrintManager();

                int enumErr = _fpm.EnumerateDevice();
                if (enumErr != (int)SGFPMError.ERROR_NONE)
                    throw new InvalidOperationException($"EnumerateDevice failed: {enumErr}");

                if (_fpm.NumberOfDevice <= 0)
                    throw new InvalidOperationException("No SecuGen device detected after restart.");

                int initErr = _fpm.Init(SGFPMDeviceName.DEV_AUTO);
                if (initErr != (int)SGFPMError.ERROR_NONE)
                    throw new InvalidOperationException($"Init failed: {initErr}");

                int openErr = _fpm.OpenDevice((int)SGFPMPortAddr.USB_AUTO_DETECT);
                if (openErr != (int)SGFPMError.ERROR_NONE)
                    throw new InvalidOperationException($"OpenDevice failed: {openErr}");

                _deviceOpened = true;
                _initialized = true;

                LoadDeviceInfo_NoLock();

                _lastInitError = null;
                _lastAutoError = null;
                _lastAutoErrorUtc = null;
                _consecutiveAutoErrors = 0;

                return true;
            }
            catch (Exception ex)
            {
                _lastInitError = $"RestartDevice({reason}) failed: {ex.Message}";
                return false;
            }
        }

        private int CaptureImage_NoLock(byte[] imageBuffer, int timeoutMs, int qualityTarget)
        {
            try
            {
                return _fpm!.GetImageEx(imageBuffer, timeoutMs, 0L, qualityTarget);
            }
            catch
            {
                int err = (int)SGFPMError.ERROR_FUNCTION_FAILED;

                for (int attempt = 1; attempt <= 20; attempt++)
                {
                    err = _fpm!.GetImage(imageBuffer);
                    if (err == (int)SGFPMError.ERROR_NONE)
                        return err;

                    Thread.Sleep(200);
                }

                return err;
            }
        }

        private void EnsureReady_NoLock()
        {
            if (!_initialized || !_deviceOpened || _fpm == null)
                throw new InvalidOperationException("Fingerprint device not initialized/opened. Call Initialize() first.");
        }

        private void LoadDeviceInfo_NoLock()
        {
            var info = new SGFPMDeviceInfoParam();
            int err = _fpm!.GetDeviceInfo(info);
            if (err != (int)SGFPMError.ERROR_NONE)
                throw new InvalidOperationException($"GetDeviceInfo failed: {err}");

            _imageWidth = info.ImageWidth;
            _imageHeight = info.ImageHeight;
            _imageDpi = info.ImageDPI > 0 ? info.ImageDPI : 500;

            if (_imageWidth <= 0 || _imageHeight <= 0)
                throw new InvalidOperationException($"Invalid device image size: {_imageWidth}x{_imageHeight}");
        }

        public void Dispose()
        {
            Close();

            lock (_sync)
            {
                try { _fpm?.Dispose(); } catch { }
                _fpm = null;
                _initialized = false;
            }
        }
    }

    public sealed record CaptureResult(
        byte[] Image,
        byte[] Template,
        int Quality,
        int Width,
        int Height,
        int Dpi,
        DateTimeOffset CapturedAtUtc
    );
}