# The image that student programs run in. It contains Python and the two maths
# libraries the questions need, and nothing from this project.
#
#   docker build -t mdc-sandbox sandbox
FROM python:3.13-slim
RUN pip install --no-cache-dir "numpy>=2.1,<3" "sympy>=1.13,<2"
USER 65534:65534
