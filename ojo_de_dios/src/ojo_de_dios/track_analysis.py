"""
High-sensitivity multi-frame kinematic and statistical track analysis for Ojo de Dios.

Mathematical basis (unit sphere, elevation phi in [-90, 90] deg, azimuth lam in [0, 360) deg):
  1. Vincenty great-circle angular separation (stable for 0 deg, 0.001 deg, 90 deg, 180 deg):
       y = sqrt((cos(phi2)*sin(dlam))^2 + (cos(phi1)*sin(phi2) - sin(phi1)*cos(phi2)*cos(dlam))^2)
       x = sin(phi1)*sin(phi2) + cos(phi1)*cos(phi2)*cos(dlam)
       theta = atan2(y, x)
  2. Initial and final great-circle bearings (course on celestial sphere).
  3. Gnomonic tangent-plane projection centered on the normalized mean unit vector u0:
       x_i = (u_i . e_E) / (u_i . u0),   y_i = (u_i . e_N) / (u_i . u0)
     A constant-angular-velocity great-circle track projects to a straight line:
       x(tau) = a_x + b_x * tau,   y(tau) = a_y + b_y * tau
     Solved via weighted least squares (weights w_i = 1 / sigma_i^2), yielding:
       chi2, dof = 2*N - 4, chi2_red = chi2 / dof (for N >= 3),
       angular residuals (deg and arcsec) and normalized Mahalanobis residual z_i.
  4. Strict rules:
       - v_t = omega * R and sigma_{v_t} = sqrt((R*sigma_omega)^2 + (omega*sigma_R)^2)
         are computed ONLY when measured R > 0 and sigma_R > 0 are provided.
       - desviacion_medible is True ONLY when N >= 3 and max_z_sigma > 3.0 with valid sigma > 0.
       - sigma_calibrado is explicitly reported (False while no empirical GNSS/NTP camera
         calibration exists).
       - Never declares FANI (anomaly_claim is always False).
"""
from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any, Sequence

ARCSEC_PER_DEG = 3600.0
RAD_TO_DEG = 180.0 / math.pi
DEG_TO_RAD = math.pi / 180.0
UMBRAL_Z_SIGMA = 3.0


def _wrap_rad_pi(angle_rad: float) -> float:
    return (angle_rad + math.pi) % (2.0 * math.pi) - math.pi


def _wrap_deg_180(angle_deg: float) -> float:
    return (angle_deg + 180.0) % 360.0 - 180.0


def _parse_utc(t: str | datetime) -> datetime:
    if isinstance(t, datetime):
        if t.tzinfo is None:
            raise ValueError("t_utc debe incluir zona horaria (ISO8601 con Z u offset)")
        return t.astimezone(timezone.utc)
    if not isinstance(t, str) or not t.strip():
        raise ValueError("t_utc ausente o vacio")
    dt = datetime.fromisoformat(t.strip().replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("t_utc debe incluir zona horaria (ISO8601 con Z u offset)")
    return dt.astimezone(timezone.utc)


def _finite_float(val: Any, name: str) -> float:
    if isinstance(val, bool) or val is None:
        raise ValueError(f"{name} ausente o invalido")
    try:
        f = float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} no numerico") from exc
    if not math.isfinite(f):
        raise ValueError(f"{name} no finito")
    return f


def azel_to_unit_vec(az_deg: float, el_deg: float) -> tuple[float, float, float]:
    """Convert topocentric (az_deg, el_deg) to unit vector (East, North, Up)."""
    az = math.radians(az_deg)
    el = math.radians(el_deg)
    cos_el = math.cos(el)
    return (cos_el * math.sin(az), cos_el * math.cos(az), math.sin(el))


def great_circle_sep_rad(az1_deg: float, el1_deg: float, az2_deg: float, el2_deg: float) -> float:
    """
    Exact great-circle angular separation (radians) using Vincenty's spherical formula.
    Numerically stable across [0, pi], including ultra-small angles and antipodal points.
    """
    phi1 = math.radians(el1_deg)
    phi2 = math.radians(el2_deg)
    dlam = _wrap_rad_pi(math.radians(az2_deg - az1_deg))

    sin_p1, cos_p1 = math.sin(phi1), math.cos(phi1)
    sin_p2, cos_p2 = math.sin(phi2), math.cos(phi2)
    sin_dl, cos_dl = math.sin(dlam), math.cos(dlam)

    t1 = cos_p2 * sin_dl
    t2 = cos_p1 * sin_p2 - sin_p1 * cos_p2 * cos_dl
    y = math.hypot(t1, t2)
    x = sin_p1 * sin_p2 + cos_p1 * cos_p2 * cos_dl
    return math.atan2(y, x)


def great_circle_sep_deg(az1_deg: float, el1_deg: float, az2_deg: float, el2_deg: float) -> float:
    """Exact great-circle angular separation (degrees) using Vincenty's spherical formula."""
    return great_circle_sep_rad(az1_deg, el1_deg, az2_deg, el2_deg) * RAD_TO_DEG


def _initial_bearing_deg(az1_deg: float, el1_deg: float, az2_deg: float, el2_deg: float) -> float:
    phi1 = math.radians(el1_deg)
    phi2 = math.radians(el2_deg)
    dlam = _wrap_rad_pi(math.radians(az2_deg - az1_deg))
    x = math.sin(dlam) * math.cos(phi2)
    y = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(dlam)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def great_circle_bearings_deg(
    az1_deg: float, el1_deg: float, az2_deg: float, el2_deg: float
) -> tuple[float | None, float | None]:
    """
    Initial and final great-circle bearings (degrees in [0, 360)) from point 1 to point 2.
    Returns (None, None) for coincident points (sep < 1e-12 rad) or exact antipodes.
    """
    sep = great_circle_sep_rad(az1_deg, el1_deg, az2_deg, el2_deg)
    if sep < 1e-12 or abs(math.pi - sep) < 1e-12:
        return (None, None)
    b_init = _initial_bearing_deg(az1_deg, el1_deg, az2_deg, el2_deg)
    b_rev = _initial_bearing_deg(az2_deg, el2_deg, az1_deg, el1_deg)
    b_final = (b_rev + 180.0) % 360.0
    return (b_init, b_final)


def _wls_line(tau: Sequence[float], y: Sequence[float], sigma: Sequence[float]) -> dict[str, float]:
    """Weighted least squares fit y(tau) = a + b * tau with weights w_i = 1 / sigma_i^2."""
    s = 0.0
    st = 0.0
    sy = 0.0
    stt = 0.0
    sty = 0.0
    for ti, yi, si in zip(tau, y, sigma):
        w = 1.0 / (si * si)
        s += w
        st += w * ti
        sy += w * yi
        stt += w * ti * ti
        sty += w * ti * yi
    det = s * stt - st * st
    if det <= 0.0 or not math.isfinite(det):
        raise ValueError("ajuste WLS degenerado (timestamps sin dispersion)")
    a = (stt * sy - st * sty) / det
    b = (s * sty - st * sy) / det
    var_a = stt / det
    var_b = s / det
    return {"a": a, "b": b, "var_a": max(0.0, var_a), "var_b": max(0.0, var_b)}


def _local_tangent_basis(u0: tuple[float, float, float]) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    """Return orthonormal tangent basis (e_E, e_N) at unit vector u0 = (ux, uy, uz)."""
    ux, uy, uz = u0
    # Up vector is (0, 0, 1); East = normalize(Up x u0) -> (-uy, ux, 0) if not near zenith/nadir
    horiz = math.hypot(ux, uy)
    if horiz > 1e-6:
        # Standard topocentric tangent: e_E = (uy/h, -ux/h, 0) Wait: let's check sign!
        # u0 = (cos(el)sin(az), cos(el)cos(az), sin(el)).
        # du/d(az) = (cos(el)cos(az), -cos(el)sin(az), 0) -> unit vector in +az direction: (uy/h, -ux/h, 0).
        e_east = (uy / horiz, -ux / horiz, 0.0)
        # du/d(el) = (-sin(el)sin(az), -sin(el)cos(az), cos(el)) -> (-uz*ux/h, -uz*uy/h, h)
        e_north = (-uz * ux / horiz, -uz * uy / horiz, horiz)
    else:
        # Near zenith or nadir: pick canonical East=(1,0,0), North=(0,1,0)
        e_east = (1.0, 0.0, 0.0)
        e_north = (0.0, 1.0, 0.0)
    return e_east, e_north


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def analyze_track(
    points: Sequence[dict[str, Any]],
    *,
    sigma_calibrado: bool = False,
) -> dict[str, Any]:
    """
    Perform multi-frame kinematic and statistical analysis on a sequence of sky observations.

    Each point requires:
      t_utc (ISO8601 with tz or datetime), az_deg in [0, 360), el_deg in [-90, 90],
      sigma_az_deg > 0, sigma_el_deg > 0.
    Optional measured range:
      r_medido_m > 0, sigma_r_m > 0.
    """
    if not isinstance(points, Sequence) or len(points) < 2:
        raise ValueError("se requieren al menos 2 puntos para analizar una pista")

    parsed: list[dict[str, Any]] = []
    for idx, p in enumerate(points):
        if not isinstance(p, dict):
            raise ValueError(f"punto[{idx}] debe ser un objeto")
        t_dt = _parse_utc(p.get("t_utc"))
        az = _finite_float(p.get("az_deg"), f"points[{idx}].az_deg")
        el = _finite_float(p.get("el_deg"), f"points[{idx}].el_deg")
        if not (0.0 <= az < 360.0):
            raise ValueError(f"points[{idx}].az_deg fuera de [0, 360)")
        if not (-90.0 <= el <= 90.0):
            raise ValueError(f"points[{idx}].el_deg fuera de [-90, 90]")
        s_az = _finite_float(p.get("sigma_az_deg"), f"points[{idx}].sigma_az_deg")
        s_el = _finite_float(p.get("sigma_el_deg"), f"points[{idx}].sigma_el_deg")
        if s_az <= 0.0 or s_el <= 0.0:
            raise ValueError(f"points[{idx}].sigma_az_deg y sigma_el_deg deben ser > 0")

        r_val = p.get("r_medido_m")
        sr_val = p.get("sigma_r_m")
        r_m = None
        sr_m = None
        if r_val is not None:
            r_m = _finite_float(r_val, f"points[{idx}].r_medido_m")
            if r_m <= 0.0:
                raise ValueError(f"points[{idx}].r_medido_m debe ser > 0")
        if sr_val is not None:
            sr_m = _finite_float(sr_val, f"points[{idx}].sigma_r_m")
            if sr_m <= 0.0:
                raise ValueError(f"points[{idx}].sigma_r_m debe ser > 0")

        if parsed and t_dt <= parsed[-1]["t_dt"]:
            raise ValueError(f"points[{idx}].t_utc debe ser estrictamente creciente")

        parsed.append({
            "t_dt": t_dt,
            "t_utc": t_dt.isoformat().replace("+00:00", "Z"),
            "az_deg": az,
            "el_deg": el,
            "sigma_az_deg": s_az,
            "sigma_el_deg": s_el,
            "r_medido_m": r_m,
            "sigma_r_m": sr_m,
            "u": azel_to_unit_vec(az, el),
        })

    n = len(parsed)
    t0 = parsed[0]["t_dt"]
    times_s = [(p["t_dt"] - t0).total_seconds() for p in parsed]
    duracion_s = times_s[-1]

    # Segment kinematics
    tramos: list[dict[str, Any]] = []
    omegas_deg_s: list[float] = []
    mid_times_s: list[float] = []
    total_arc_deg = 0.0
    for i in range(n - 1):
        p1, p2 = parsed[i], parsed[i + 1]
        dt_s = times_s[i + 1] - times_s[i]
        sep_rad = great_circle_sep_rad(p1["az_deg"], p1["el_deg"], p2["az_deg"], p2["el_deg"])
        sep_deg = sep_rad * RAD_TO_DEG
        total_arc_deg += sep_deg
        w_deg_s = sep_deg / dt_s
        w_rad_s = sep_rad / dt_s
        b_init, b_final = great_circle_bearings_deg(p1["az_deg"], p1["el_deg"], p2["az_deg"], p2["el_deg"])
        omegas_deg_s.append(w_deg_s)
        mid_times_s.append(0.5 * (times_s[i] + times_s[i + 1]))
        tramos.append({
            "indice": i,
            "dt_s": round(dt_s, 6),
            "sep_deg": round(sep_deg, 6),
            "omega_deg_s": round(w_deg_s, 6),
            "omega_rad_s": round(w_rad_s, 8),
            "rumbo_inicial_deg": None if b_init is None else round(b_init, 4),
            "rumbo_final_deg": None if b_final is None else round(b_final, 4),
        })

    # Angular accelerations and heading changes between consecutive segments
    alphas_deg_s2: list[float] = []
    cambios_rumbo_deg: list[float] = []
    for j in range(len(tramos) - 1):
        dt_mid = mid_times_s[j + 1] - mid_times_s[j]
        alpha_j = (omegas_deg_s[j + 1] - omegas_deg_s[j]) / dt_mid
        alphas_deg_s2.append(alpha_j)
        b_in = tramos[j]["rumbo_final_deg"]
        b_out = tramos[j + 1]["rumbo_inicial_deg"]
        if b_in is not None and b_out is not None:
            cambios_rumbo_deg.append(abs(_wrap_deg_180(b_out - b_in)))

    omega_mean_deg_s = sum(omegas_deg_s) / len(omegas_deg_s)
    omega_max_deg_s = max(omegas_deg_s)
    alpha_max_abs = max((abs(a) for a in alphas_deg_s2), default=0.0)
    alpha_rms = math.sqrt(sum(a * a for a in alphas_deg_s2) / len(alphas_deg_s2)) if alphas_deg_s2 else 0.0
    max_cambio_rumbo = max(cambios_rumbo_deg, default=0.0)

    # Gnomonic tangent-plane constant-angular-velocity WLS fit
    mx = sum(p["u"][0] for p in parsed)
    my = sum(p["u"][1] for p in parsed)
    mz = sum(p["u"][2] for p in parsed)
    mnorm = math.sqrt(mx * mx + my * my + mz * mz)
    if mnorm < 1e-9:
        u0 = parsed[0]["u"]
    else:
        u0 = (mx / mnorm, my / mnorm, mz / mnorm)
    e_east, e_north = _local_tangent_basis(u0)

    proj_x: list[float] = []
    proj_y: list[float] = []
    sig_x: list[float] = []
    sig_y: list[float] = []
    proyeccion_usada = "gnomonica_plano_tangente"
    for p in parsed:
        c = _dot(p["u"], u0)
        pe = _dot(p["u"], e_east)
        pn = _dot(p["u"], e_north)
        if c > 1e-6:
            proj_x.append(pe / c)
            proj_y.append(pn / c)
        else:
            # Fallback for wide (>180 deg) tracks: equidistant azimuthal
            proyeccion_usada = "equidistante_acimutal_fallback"
            theta = math.acos(max(-1.0, min(1.0, c)))
            sin_t = math.hypot(pe, pn)
            scale = (theta / sin_t) if sin_t > 1e-12 else 1.0
            proj_x.append(pe * scale)
            proj_y.append(pn * scale)
        cos_el = max(abs(math.cos(math.radians(p["el_deg"]))), 1e-6)
        sig_x.append(p["sigma_az_deg"] * DEG_TO_RAD * cos_el)
        sig_y.append(p["sigma_el_deg"] * DEG_TO_RAD)

    t_mean = sum(times_s) / n
    tau = [t - t_mean for t in times_s]
    fit_x = _wls_line(tau, proj_x, sig_x)
    fit_y = _wls_line(tau, proj_y, sig_y)

    residuos: list[dict[str, Any]] = []
    chi2 = 0.0
    max_z = 0.0
    max_res_deg = 0.0
    for i in range(n):
        rx = proj_x[i] - (fit_x["a"] + fit_x["b"] * tau[i])
        ry = proj_y[i] - (fit_y["a"] + fit_y["b"] * tau[i])
        zx = rx / sig_x[i]
        zy = ry / sig_y[i]
        zi = math.hypot(zx, zy)
        chi2 += zx * zx + zy * zy
        res_rad = math.hypot(rx, ry)
        res_deg = res_rad * RAD_TO_DEG
        if zi > max_z:
            max_z = zi
        if res_deg > max_res_deg:
            max_res_deg = res_deg
        residuos.append({
            "indice": i,
            "t_utc": parsed[i]["t_utc"],
            "residuo_deg": round(res_deg, 6),
            "residuo_arcsec": round(res_deg * ARCSEC_PER_DEG, 3),
            "z_sigma": round(zi, 4),
        })

    dof = 2 * n - 4
    chi2_red = (chi2 / dof) if dof > 0 else None

    # Fitted angular speed and uncertainty (rad/s)
    bx, by = fit_x["b"], fit_y["b"]
    omega_fit_rad_s = math.hypot(bx, by)
    if omega_fit_rad_s > 1e-12:
        sigma_omega_fit_rad_s = math.sqrt(
            (bx * bx * fit_x["var_b"] + by * by * fit_y["var_b"]) / (omega_fit_rad_s * omega_fit_rad_s)
        )
    else:
        sigma_omega_fit_rad_s = math.sqrt(fit_x["var_b"] + fit_y["var_b"])

    # Strict omega * R rule: ONLY when measured r_medido_m > 0 AND sigma_r_m > 0 exist
    r_valid = [(p["r_medido_m"], p["sigma_r_m"]) for p in parsed if p["r_medido_m"] is not None and p["sigma_r_m"] is not None]
    if r_valid:
        w_sum = sum(1.0 / (sr * sr) for _, sr in r_valid)
        r_weighted = sum(r / (sr * sr) for r, sr in r_valid) / w_sum
        sigma_r_weighted = math.sqrt(1.0 / w_sum)
        v_t = omega_fit_rad_s * r_weighted
        sigma_v_t = math.hypot(r_weighted * sigma_omega_fit_rad_s, omega_fit_rad_s * sigma_r_weighted)
        omega_r_block = {
            "omega_r_calculado": True,
            "n_puntos_con_r_medido": len(r_valid),
            "r_ponderado_m": round(r_weighted, 3),
            "sigma_r_ponderado_m": round(sigma_r_weighted, 3),
            "v_tangencial_m_s": round(v_t, 4),
            "sigma_v_tangencial_m_s": round(sigma_v_t, 4),
            "formula": "v_t = omega_rad_s * R; sigma_{v_t} = sqrt((R*sigma_omega)^2 + (omega*sigma_R)^2)",
        }
    else:
        omega_r_block = {
            "omega_r_calculado": False,
            "n_puntos_con_r_medido": 0,
            "r_ponderado_m": None,
            "sigma_r_ponderado_m": None,
            "v_tangencial_m_s": None,
            "sigma_v_tangencial_m_s": None,
            "motivo": "sin_distancia_R_medida_con_incertidumbre_sigma_R",
        }

    desviacion_medible = (n >= 3) and (max_z > UMBRAL_Z_SIGMA)
    cal = bool(sigma_calibrado)

    return {
        "n_puntos": n,
        "duracion_s": round(duracion_s, 6),
        "arco_total_deg": round(total_arc_deg, 6),
        "cinematica": {
            "omega_mean_deg_s": round(omega_mean_deg_s, 6),
            "omega_mean_rad_s": round(omega_mean_deg_s * DEG_TO_RAD, 8),
            "omega_max_deg_s": round(omega_max_deg_s, 6),
            "omega_max_rad_s": round(omega_max_deg_s * DEG_TO_RAD, 8),
            "omega_fit_deg_s": round(omega_fit_rad_s * RAD_TO_DEG, 6),
            "omega_fit_rad_s": round(omega_fit_rad_s, 8),
            "sigma_omega_fit_rad_s": round(sigma_omega_fit_rad_s, 8),
            "alpha_max_abs_deg_s2": round(alpha_max_abs, 6),
            "alpha_rms_deg_s2": round(alpha_rms, 6),
            "max_cambio_rumbo_deg": round(max_cambio_rumbo, 4),
            "tramos": tramos,
        },
        "ajuste_lineal_tangente": {
            "proyeccion": proyeccion_usada,
            "chi2": round(chi2, 4),
            "dof": dof,
            "chi2_red": None if chi2_red is None else round(chi2_red, 4),
            "max_z_sigma": round(max_z, 4),
            "max_residuo_deg": round(max_res_deg, 6),
            "max_residuo_arcsec": round(max_res_deg * ARCSEC_PER_DEG, 3),
            "residuos": residuos,
        },
        "omega_r": omega_r_block,
        "omega_r_calculado": omega_r_block["omega_r_calculado"],
        "desviacion_medible": desviacion_medible,
        "umbral_z_sigma": UMBRAL_Z_SIGMA,
        "sigma_calibrado": cal,
        "sigma_calibrado_nota": (
            "sigma calibrado empiricamente"
            if cal
            else "sigma NO calibrado empiricamente (pendiente camara GNSS/NTP); max_z_sigma depende del sigma declarado"
        ),
        "anomaly_claim": False,
    }
