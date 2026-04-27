using Microsoft.Extensions.Hosting;
using System;
using System.Threading;
using System.Threading.Tasks;

namespace SecuGenScannerServiceNew.Services
{
    /// <summary>
    /// Option B watchdog:
    /// - If autoscan is running but no successful capture for too long OR too many errors -> RestartDevice()
    /// - Also attempts Initialize() if not ready
    /// </summary>
    public sealed class FingerprintWatchdogService : BackgroundService
    {
        private readonly FingerprintSdkService _sdk;

        // Tune these if needed
        private const int TickMs = 2000;                 // watchdog check interval
        private const int NoCaptureRestartSeconds = 25;  // if auto running and no capture/ok for this long -> restart
        private const int ErrorRestartThreshold = 8;     // if consecutive errors >= this -> restart (extra safety)

        public FingerprintWatchdogService(FingerprintSdkService sdk)
        {
            _sdk = sdk;
        }

        protected override async Task ExecuteAsync(CancellationToken stoppingToken)
        {
            while (!stoppingToken.IsCancellationRequested)
            {
                try
                {
                    if (!_sdk.IsReady)
                    {
                        // try initialize again
                        _sdk.Initialize();
                    }
                    else if (_sdk.IsAutoRunning)
                    {
                        var lastOk = _sdk.LastAutoOkUtc ?? _sdk.LastCaptureUtc;
                        var now = DateTimeOffset.UtcNow;

                        if (lastOk.HasValue)
                        {
                            var gap = (now - lastOk.Value).TotalSeconds;
                            if (gap >= NoCaptureRestartSeconds)
                            {
                                _sdk.RestartDevice("watchdog_no_capture");
                            }
                        }

                        if (_sdk.ConsecutiveAutoErrors >= ErrorRestartThreshold)
                        {
                            _sdk.RestartDevice("watchdog_errors");
                        }
                    }
                }
                catch
                {
                    // swallow: watchdog must never crash the process
                }

                try { await Task.Delay(TickMs, stoppingToken); } catch { }
            }
        }
    }
}