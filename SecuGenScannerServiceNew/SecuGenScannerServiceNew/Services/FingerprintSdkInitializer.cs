namespace SecuGenScannerServiceNew.Services;

using Microsoft.Extensions.Hosting;
using System.Threading;
using System.Threading.Tasks;

public sealed class FingerprintSdkInitializer : IHostedService
{
    private readonly FingerprintSdkService _sdk;

    public FingerprintSdkInitializer(FingerprintSdkService sdk)
    {
        _sdk = sdk;
    }

    public Task StartAsync(CancellationToken cancellationToken)
    {
        try
        {
            _sdk.Initialize();
        }
        catch
        {
            // Do not crash API. Health will show LastInitError.
        }

        return Task.CompletedTask;
    }

    public Task StopAsync(CancellationToken cancellationToken)
    {
        try
        {
            _sdk.Close();
        }
        catch { }

        return Task.CompletedTask;
    }
}