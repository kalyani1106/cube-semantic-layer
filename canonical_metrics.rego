package canonical.metrics

import rego.v1

default allow := false

# Admin can access all canonical metrics.
allow if {
    input.role == "admin"
}

# Analyst can access internal and confidential metrics
# only when their department is authorized.
allow if {
    input.role == "analyst"
    input.metric_classification == "internal"
}

allow if {
    input.role == "analyst"
    input.metric_classification == "confidential"
    input.department == input.metric_department
}

# Managers can access metrics belonging to their department.
allow if {
    input.role == "manager"
    input.department == input.metric_department
}

# Viewers can access internal metrics only.
allow if {
    input.role == "viewer"
    input.metric_classification == "internal"
}

