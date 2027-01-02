using System;

namespace Relay
{
    /// <summary>Runs the Unity adapter's session without Unity. "--unit" runs the tests of its parts instead.</summary>
    static class Program
    {
        static int Main(string[] args)
        {
            if (args.Length > 0 && args[0] == "--unit") return UnitTests.Run();
            StartOptions options = StartOptions.Read(args, Environment.GetEnvironmentVariable);
            string problem = options.Problem();
            if (problem != null)
            {
                Console.Error.WriteLine(problem);
                return Session.ExitFailed;
            }
            var world = new Vespera(options.SceneVariant, options.SceneDoorway);
            string fault = Environment.GetEnvironmentVariable("RELAY_TEST_PICTURE_FAULT") ?? "";
            IRenderer renderer = new SoftwareRenderer(options.Width, options.Height);
            if (fault != "") renderer = new FaultyRenderer(renderer, world, fault);
            using var session = new Session(options, renderer, world, Console.Error.WriteLine);
            while (session.Pump(250)) { }
            return session.ExitCode;
        }
    }
}
