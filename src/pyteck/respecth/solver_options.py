"""Supported ReactorNet option defaults shared by controls and integration."""
# Cantera ReactorNet defaults. Zero maximum timestep uses the model's automatic cap.
REACTOR_NET_DEFAULTS = {
    'max_err_test_fails': 10,
    'max_order': 5,
    'max_steps': 20000,
    'max_time_step': 0.0,
}
