"""Portal geometry, rigid SE(3) transforms, oblique clipping, and depth helpers."""

from relay.portal.depth import (
    compute_visible_aperture,
    linearize_depth,
    linearize_depth_rev_finite,
    linearize_depth_rev_inf,
    linearize_depth_std,
)
from relay.portal.geometry import (
    F,
    H,
    HALF,
    U,
    V,
    W,
    Player,
    facade,
    make_grid,
    mask,
)
from relay.portal.oblique import (
    frustum_straddle_distance,
    oblique_projection,
    perspective_gl,
    perspective_rev_z,
    perspective_vk_d3d_std,
    should_disable_oblique_clip,
    view_space_portal_plane,
)
from relay.portal.transforms import (
    CameraPose,
    PortalFrame,
    PortalLink,
    PortalProjector,
    swept_portal_crossing,
)

__all__ = [
    "W",
    "H",
    "F",
    "HALF",
    "U",
    "V",
    "make_grid",
    "Player",
    "mask",
    "facade",
    "CameraPose",
    "PortalFrame",
    "PortalLink",
    "PortalProjector",
    "swept_portal_crossing",
    "perspective_gl",
    "perspective_vk_d3d_std",
    "perspective_rev_z",
    "view_space_portal_plane",
    "oblique_projection",
    "frustum_straddle_distance",
    "should_disable_oblique_clip",
    "linearize_depth_std",
    "linearize_depth_rev_finite",
    "linearize_depth_rev_inf",
    "linearize_depth",
    "compute_visible_aperture",
]
