# Data shipped with the package

## `brillinger_profiles.npz`

Measured spindle drive power of five CNC milling jobs, in kW, averaged to 1 s,
one array per job (`WG_Rueckseite_Al`, `WG_Vorderseite_Al`, `WG_Vorderseite_PLA`,
`Enerman_Al`, `Enerman_PLA`). Regenerative-braking (negative) values were clipped
to zero.

Derived from: Brillinger, M. (2025). *CNC Machining Data Repository - Geometry, NC Code & High-Frequency Energy Consumption Data for Aluminum and Plastic Machining*.
Mendeley Data, V2, https://doi.org/10.17632/gtvvwmz7r7.2 — licensed **CC BY 4.0**
(https://creativecommons.org/licenses/by/4.0/). Changes: extraction of the spindle
power channel (POWER|5), clipping of negative values, averaging of the ~500 Hz
servo samples into 1 s means, by `paper2_anchored_detector/extract_brillinger_profiles.py`.

This file is distributed under CC BY 4.0, not under the MIT licence of the code.
Please cite the dataset when you use it.
