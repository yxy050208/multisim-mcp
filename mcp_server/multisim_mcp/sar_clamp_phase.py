"""Bound the extra small-signal phase of the two independently populated input clamps."""
import cmath
import math


def phase_span(center, spans):
    """Extreme angles of an affine box inside the right half-plane."""
    if center.real <= sum(abs(v.real) for v in spans):
        raise ValueError("Phase envelope crosses its unwrapping boundary")
    result = []
    for sign in (-1, 1):
        low, high = -math.pi/2, math.pi/2
        for _ in range(50):
            angle = (low+high)/2
            rotation = cmath.exp(-1j*angle)
            support = (center*rotation).imag + sign*sum(abs((z*rotation).imag) for z in spans)
            if support > 0:
                low = angle
            else:
                high = angle
        result.append(low if sign < 0 else high)
    return result


def protected_phase_bound(hz, ports, r_limits, tau_limits, cap_max_nf):
    """Enclose the split ladders including independent 0..2 pF per reverse-biased junction.

    With Rs before the clamp and Rt after it, the two-port input equation is
    (1+Rs*Y)*V + (R+Rs*Rt*Y)*I = Vin. R includes the trim, I includes the
    filter capacitor. Bound every nonnegative product separately to retain
    coverage when component values and measured trim choices are correlated.
    """
    w = 2*math.pi*hz
    (yaa,yba,haa,hba), (yab,ybb,hab,hbb) = ports
    rs_max = 1100*1.001
    tail_max = r_limits[1] - 1100*.999
    common_phase = cmath.phase(1 + 1j*w*sum(tau_limits)*.5e-9)
    rotate = cmath.exp(-1j*common_phase)
    spans = []
    for a,b in ((haa,hab),(hba,hbb)):
        # va and vb here are the numerators after division by the common determinant.
        terms = [(a*(-yab)+b*yaa, r_limits), (b*(-yba)+a*ybb, r_limits),
                 (b*1j*w*1e-9,tau_limits), (a*1j*w*1e-9,tau_limits)]
        for diag, cross in ((b, b*yaa-a*yab), (a, a*ybb-b*yba)):
            for direction, ymax in ((1.,1e-10), (1j,w*4e-12)):
                m = rs_max*ymax
                n = m*tail_max
                terms.extend(((diag*direction,(0.,m)), (cross*direction,(0.,n)),
                              (diag*direction*1j*w,(0.,n*cap_max_nf*1e-9))))
        center = a+b+sum(k*(lo+hi)/2 for k,(lo,hi) in terms)
        halfwidths = [k*(hi-lo)/2*rotate for k,(lo,hi) in terms]
        spans.append(phase_span(center*rotate, halfwidths))
    left,right = spans
    return max(abs(left[1]-right[0]),abs(right[1]-left[0]))*1e9/w
