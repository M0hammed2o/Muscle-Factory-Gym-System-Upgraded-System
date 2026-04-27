using Microsoft.Extensions.Hosting;
using SecuGen.FDxSDKPro.Windows;
using System.Collections.Concurrent;

public class AutoCaptureService : BackgroundService
{
    private readonly object _lock = new();
    private readonly ConcurrentQueue<string> _templates = new();
    private volatile bool _enabled = false;

    private SGFingerPrintManager? _fpm;
    private SGFPMDeviceInfoParam? _info;

    public void Enable(bool enabled) => _enabled = enabled;

    public bool TryDequeue(out string template) => _templates.TryDequeue(out template);

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        // Initialize once
        try
        {
            lock (_lock)
            {
                _fpm = new SGFingerPrintManager();
                var err = _fpm.Init(SGFPMDeviceName.DEV_AUTO);
                if (err != (int)SGFPMError.ERROR_NONE) return;

                err = _fpm.OpenDevice(0);
                if (err != (int)SGFPMError.ERROR_NONE) return;

                _info = new SGFPMDeviceInfoParam();
                err = _fpm.GetDeviceInfo(_info);
                if (err != (int)SGFPMError.ERROR_NONE) return;
            }
        }
        catch
        {
            return;
        }

        while (!stoppingToken.IsCancellationRequested)
        {
            if (!_enabled)
            {
                await Task.Delay(200, stoppingToken);
                continue;
            }

            try
            {
                string? template = null;

                lock (_lock)
                {
                    if (_fpm == null || _info == null) return;

                    int width = _info.ImageWidth;
                    int height = _info.ImageHeight;
                    var imageBuffer = new byte[width * height];

                    // Prefer GetImageEx if available
                    int err;
                    int timeoutMs = 10000;
                    int imageQuality = 50;

                    // If your SDK lacks GetImageEx, replace with GetImage loop
                    err = _fpm.GetImageEx(imageBuffer, timeoutMs, 0L, imageQuality);

                    if (err != (int)SGFPMError.ERROR_NONE)
                        return; // or continue; depending on how you want to handle it

                    int maxTemplateSize = 0;
                    err = _fpm.GetMaxTemplateSize(ref maxTemplateSize);
                    if (err != (int)SGFPMError.ERROR_NONE || maxTemplateSize <= 0) return;

                    var templateBuffer = new byte[maxTemplateSize];
                    var fingerInfo = new SGFPMFingerInfo
                    {
                        FingerNumber = (SGFPMFingerPosition)0,
                        ImageQuality = 50,
                        ImpressionType = 0
                    };

                    err = _fpm.CreateTemplate(fingerInfo, imageBuffer, templateBuffer);
                    if (err != (int)SGFPMError.ERROR_NONE) return;

                    template = Convert.ToBase64String(templateBuffer);
                }

                if (!string.IsNullOrWhiteSpace(template))
                {
                    _templates.Enqueue(template);
                }

                // small delay so it doesn't spam captures
                await Task.Delay(250, stoppingToken);
            }
            catch
            {
                await Task.Delay(500, stoppingToken);
            }
        }

        // Cleanup
        lock (_lock)
        {
            try { _fpm?.CloseDevice(); } catch { }
            try { _fpm?.Dispose(); } catch { }
            _fpm = null;
            _info = null;
        }
    }
}