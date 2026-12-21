namespace ModelBrowser.Services;

/// <summary>User-tunable hair physics parameters, saved per model in viewer.json.</summary>
public sealed class HairConfig
{
    /// <summary>Gravity multiplier (0..1e9, 1 = default; viewer range is user-expandable).</summary>
    public double Gravity { get; set; } = 1.0;
    /// <summary>Weight / inertia multiplier (0.1..1000, 1 = default; the viewer slider upper bound is user-expandable).</summary>
    public double Weight { get; set; } = 1.0;
    /// <summary>Air drag multiplier (0..1e9, 1 = default; viewer range is user-expandable).</summary>
    public double Air { get; set; } = 1.0;
    /// <summary>Per-hair-material stiffness curves: key = hair system index ("0", "1", ...), value = 5 control points at root / 25% / 50% / 75% / tip in percent (0..100).</summary>
    public Dictionary<string, double[]>? Curves { get; set; }
    /// <summary>Styled short-lock (bangs) swing multiplier (0..1e9, 1 = default; viewer range is user-expandable).</summary>
    public double Swing { get; set; } = 1.0;
    /// <summary>Body-collision bounce in percent (0 = absorb / drape, higher = springier; viewer range is user-expandable).</summary>
    public double Collide { get; set; } = 0;
    /// <summary>Head collider radius multiplier (0.2..1e9, 1 = default; viewer range is user-expandable).</summary>
    public double HeadRadius { get; set; } = 1.0;
    /// <summary>Body / shoulder / arm collider radius multiplier (0.2..1e9, 1 = default; viewer range is user-expandable).</summary>
    public double BodyRadius { get; set; } = 1.0;

    public static HairConfig Normalize(HairConfig? c)
    {
        c ??= new HairConfig();
        Dictionary<string, double[]>? curves = null;
        if (c.Curves != null && c.Curves.Count > 0)
        {
            curves = new Dictionary<string, double[]>();
            foreach (var kv in c.Curves)
            {
                if (!int.TryParse(kv.Key, out int sysIdx) || sysIdx < 0) continue;
                if (kv.Value == null || kv.Value.Length != 5) continue;
                var arr = new double[5];
                for (int i = 0; i < 5; i++) arr[i] = Clamp(kv.Value[i], 0, 100, 0);
                curves[sysIdx.ToString()] = arr;
            }
            if (curves.Count == 0) curves = null;
        }
        return new HairConfig
        {
            Gravity = Clamp(c.Gravity, 0, 1e9, 1.0),
            Weight = Clamp(c.Weight, 0.1, 1e9, 1.0),
            Air = Clamp(c.Air, 0, 1e9, 1.0),
            Curves = curves,
            Swing = Clamp(c.Swing, 0, 1e9, 1.0),
            Collide = Clamp(c.Collide, 0, 1e9, 0),
            HeadRadius = Clamp(c.HeadRadius, 0.2, 1e9, 1.0),
            BodyRadius = Clamp(c.BodyRadius, 0.2, 1e9, 1.0),
        };
    }

    private static double Clamp(double v, double min, double max, double fallback)
    {
        if (double.IsNaN(v) || double.IsInfinity(v)) return fallback;
        return Math.Round(Math.Clamp(v, min, max), 3);
    }
}
