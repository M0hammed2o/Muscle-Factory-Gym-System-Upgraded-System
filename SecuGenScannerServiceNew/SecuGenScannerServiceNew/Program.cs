using SecuGenScannerServiceNew.Services;

var baseDir = AppContext.BaseDirectory;
var path = Environment.GetEnvironmentVariable("PATH") ?? string.Empty;
if (!path.Contains(baseDir, StringComparison.OrdinalIgnoreCase))
{
    Environment.SetEnvironmentVariable("PATH", baseDir + ";" + path);
}

var builder = WebApplication.CreateBuilder(args);

builder.Services.AddControllers();
builder.Services.AddEndpointsApiExplorer();
builder.Services.AddSwaggerGen();

builder.Services.AddSingleton<FingerprintSdkService>();
builder.Services.AddHostedService<FingerprintSdkInitializer>();

// Option B watchdog
builder.Services.AddHostedService<FingerprintWatchdogService>();

var app = builder.Build();

if (app.Environment.IsDevelopment())
{
    app.UseSwagger();
    app.UseSwaggerUI();
}

app.UseHttpsRedirection();
app.UseAuthorization();
app.MapControllers();
app.Run();