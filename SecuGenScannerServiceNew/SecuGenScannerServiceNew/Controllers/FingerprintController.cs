using Microsoft.AspNetCore.Mvc;
using SecuGen.FDxSDKPro.Windows;
using SecuGenScannerServiceNew.Services;
using System;
using System.Threading;
using System.Threading.Tasks;

namespace SecuGenScannerServiceNew.Controllers
{
    [ApiController]
    [Route("api/[controller]")]
    public class FingerprintController : ControllerBase
    {
        private readonly FingerprintSdkService _sdk;

        public FingerprintController(FingerprintSdkService sdk)
        {
            _sdk = sdk;
        }

        [HttpGet("health")]
        public IActionResult Health()
        {
            return Ok(new
            {
                success = true,
                ready = _sdk.IsReady,
                auto_running = _sdk.IsAutoRunning,

                image_width = _sdk.ImageWidth,
                image_height = _sdk.ImageHeight,
                image_dpi = _sdk.ImageDpi,

                last_capture_utc = _sdk.LastCaptureUtc,
                last_auto_ok_utc = _sdk.LastAutoOkUtc,
                last_auto_error_utc = _sdk.LastAutoErrorUtc,
                last_auto_error = _sdk.LastAutoError,
                last_init_error = _sdk.LastInitError,
                consecutive_auto_errors = _sdk.ConsecutiveAutoErrors,

                message = _sdk.IsReady ? "Fingerprint service ready." : "Fingerprint service not ready (check Initialize + device)."
            });
        }

        [HttpPost("device/reset")]
        public IActionResult ResetDevice()
        {
            var ok = _sdk.RestartDevice("manual_reset_endpoint");
            return Ok(new { success = ok, message = ok ? "Device restarted." : "Device restart failed. Check driver/USB." });
        }

        [HttpPost("capture-template")]
        public IActionResult CaptureTemplate()
        {
            try
            {
                var cap = _sdk.CaptureTemplateOnce(timeoutMs: 10000, qualityTarget: 50);

                return Ok(new
                {
                    success = true,
                    template_base64 = Convert.ToBase64String(cap.Template),
                    quality = cap.Quality,
                    width = cap.Width,
                    height = cap.Height,
                    dpi = cap.Dpi,
                    captured_at_utc = cap.CapturedAtUtc
                });
            }
            catch (Exception ex)
            {
                return StatusCode(500, new { success = false, error = ex.Message });
            }
        }

        [HttpPost("auto/start")]
        public IActionResult StartAuto()
        {
            try
            {
                // Option B defaults are embedded inside StartAutoCapture now
                _sdk.StartAutoCapture(
                    intervalMs: 250,
                    timeoutMs: 10000,
                    qualityTarget: 50,
                    activeWindowMs: 12000,
                    restWindowMs: 1500,
                    maxConsecutiveErrorsBeforeRestart: 6,
                    recycleEveryIterations: 200
                );

                return Ok(new { success = true, message = "Auto capture started." });
            }
            catch (Exception ex)
            {
                return StatusCode(500, new { success = false, error = ex.Message });
            }
        }

        [HttpPost("auto/stop")]
        public IActionResult StopAuto()
        {
            _sdk.StopAutoCapture();
            return Ok(new { success = true, message = "Auto capture stopped." });
        }

        [HttpGet("auto/latest")]
        public IActionResult LatestReturnAndClear()
        {
            if (!_sdk.TryTakeLatest(out var cap) || cap == null)
                return Ok(new { success = true, has_data = false });

            return Ok(new
            {
                success = true,
                has_data = true,
                template_base64 = Convert.ToBase64String(cap.Template),
                quality = cap.Quality,
                width = cap.Width,
                height = cap.Height,
                dpi = cap.Dpi,
                captured_at_utc = cap.CapturedAtUtc
            });
        }

        [HttpPost("auto/verify")]
        public async Task<IActionResult> AutoVerify([FromBody] AutoVerifyRequest req, CancellationToken ct)
        {
            try
            {
                if (string.IsNullOrWhiteSpace(req.stored_template_base64))
                    return BadRequest(new { success = false, error = "stored_template_base64 is required." });

                if (!_sdk.IsReady)
                    return StatusCode(503, new { success = false, error = "Fingerprint service not ready." });

                int waitMs = req.wait_ms <= 0 ? 8000 : Math.Min(req.wait_ms, 15000);
                int pollMs = req.poll_ms <= 0 ? 800 : Math.Min(req.poll_ms, 2000);

                var stored = Convert.FromBase64String(req.stored_template_base64);

                var liveCap = await _sdk.WaitAndTakeLatestAsync(waitMs, pollMs, ct);
                if (liveCap == null)
                {
                    return Ok(new
                    {
                        success = true,
                        has_live = false,
                        matched = false,
                        score = 0,
                        message = "No live scan available yet. Ensure auto/start is running and place finger on sensor."
                    });
                }

                var ageMs = (DateTimeOffset.UtcNow - liveCap.CapturedAtUtc).TotalMilliseconds;
                if (ageMs > 3000)
                {
                    return Ok(new
                    {
                        success = true,
                        has_live = false,
                        matched = false,
                        score = 0,
                        message = "A previous scan was detected but it is too old. Please scan again now."
                    });
                }

                var (matched, score) = _sdk.Verify(stored, liveCap.Template, SGFPMSecurityLevel.NORMAL);

                return Ok(new
                {
                    success = true,
                    has_live = true,
                    matched,
                    score,
                    live_quality = liveCap.Quality,
                    live_captured_at_utc = liveCap.CapturedAtUtc
                });
            }
            catch (FormatException)
            {
                return BadRequest(new { success = false, error = "Invalid base64 in request." });
            }
            catch (Exception ex)
            {
                return StatusCode(500, new { success = false, error = ex.Message });
            }
        }

        [HttpPost("verify")]
        public IActionResult Verify([FromBody] VerifyRequest req)
        {
            try
            {
                var stored = Convert.FromBase64String(req.stored_template_base64);
                var live = Convert.FromBase64String(req.live_template_base64);

                var (matched, score) = _sdk.Verify(stored, live, SGFPMSecurityLevel.NORMAL);

                return Ok(new { success = true, matched, score });
            }
            catch (Exception ex)
            {
                return StatusCode(500, new { success = false, error = ex.Message });
            }
        }

        public sealed class VerifyRequest
        {
            public string stored_template_base64 { get; set; } = "";
            public string live_template_base64 { get; set; } = "";
        }

        public sealed class AutoVerifyRequest
        {
            public string stored_template_base64 { get; set; } = "";
            public int wait_ms { get; set; } = 8000;
            public int poll_ms { get; set; } = 800;
        }
    }
}