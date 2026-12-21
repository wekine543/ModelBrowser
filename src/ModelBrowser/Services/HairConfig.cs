namespace ModelBrowser.Services;

/// <summary>User-tunable hair physics parameters, saved per model in viewer.json.</summary>
public sealed class HairConfig
{
    /// <summary>Gravity multiplier (0..3, 1 = default).</summary>
    public double Gravity { get; set; } = 1.0;
    /// <summary>Weight / inertia multiplier (0.1..1000, 1 = default; the viewer slider upper bound is user-expandable).</summary>
    public double Weight { get; set; } = 1.0;
    /// <summary>Air drag multiplier (0..4, 1 = default).</summary>
    public double Air { get; set; } = 1.0;
    /// <summary>Root / middle / tip shape stiffness in percent (0..100).</summary>
    public double Root { get; set; } = 12;
    public double Mid { get; set; } = 5;
    public double Tip { get; set; } = 0;
    /// <summary>Styled short-lock (bangs) swing multiplier (0..2, 1 = default).</summary>
    public double Swing { get; set; } = 1.0;
    /// <summary>Body-collision bounce in percent (0 = absorb, 100 = full bounce).</summary>
    public double Collide { get; set; } = 25;

    public static HairConfig Normalize(HairConfig? c)
    {
        c ??= new HairConfig();
        return new HairConfig
        {
            Gravity = Clamp(c.Gravity, 0, 3, 1.0),
            Weight = Clamp(c.Weight, 0.1, 1000, 1.0),
            Air = Clamp(c.Air, 0, 4, 1.0),
            Root = Clamp(c.Root, 0, 100, 12),
            Mid = Clamp(c.Mid, 0, 100, 5),
            Tip = Clamp(c.Tip, 0, 100, 0),
            Swing = Clamp(c.Swing, 0, 2, 1.0),
            Collide = Clamp(c.Collide, 0, 100, 25),
        };
    }

    private static double Clamp(double v, double min, double max, double fallback)
    {
        if (double.IsNaN(v) || double.IsInfinity(v)) return fallback;
        return Math.Round(Math.Clamp(v, min, max), 3);
    }
}
