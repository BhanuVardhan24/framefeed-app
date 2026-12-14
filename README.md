# framefeed-app
# FrameFeed

FrameFeed is a cloud-native social media application supporting
photo sharing, short videos and text-based posts.

The project demonstrates AWS infrastructure provisioning,
containerization, continuous integration, GitOps delivery,
progressive deployments and operational reliability.

## Application Features

- User registration and authentication
- Combined timeline
- Photo sharing
- Short video reels
- Text-only posts
- Likes and comments
- User profiles
- Media processing
- Content ownership
- Upload status tracking

## Application Services

| Service | Responsibility |
|---|---|
| Web Gateway | Frontend, authentication and combined timeline |
| Photos | Photo uploads and photo timeline |
| Reels | Video uploads and playback |
| Posts | Text-based content |
| Worker | Asynchronous media processing |

## Planned Technology Stack

### Application

- Python
- FastAPI
- PostgreSQL
- Redis
- Pillow
- FFmpeg

### Infrastructure

- AWS
- Terraform
- Ansible
- Amazon ECR
- Amazon EKS
- Application Load Balancer
- Amazon RDS
- ElastiCache
- Amazon S3
- DynamoDB
- Amazon SQS
- AWS Secrets Manager

### Delivery

- Docker
- Docker Compose
- GitHub Actions
- GitHub OIDC
- Helm
- Argo CD
- Argo Rollouts

### Security

- Gitleaks
- Trivy
- External Secrets Operator
- IAM

### Observability

- Prometheus
- Grafana
- Alertmanager
- CloudWatch
- Fluent Bit

## Release Strategy

### V1

Core application functionality, persistent storage,
asynchronous processing and observability.

### V2

Read scalability, pagination and caching improvements.

### V3

Resilience, processing backlog management and recovery.

## Repository Structure

- framefeed-app — Application source and continuous integration
- framefeed-gitops — Infrastructure and deployment configuration

## Development Workflow

1. Create a feature branch.
2. Develop and validate locally.
3. Execute pre-commit checks.
4. Push the feature branch.
5. Create a pull request.
6. Complete CI validation.
7. Merge through GitHub.
8. Publish immutable container images.
9. Promote through the GitOps repository.
10. Deploy using Argo CD and Argo Rollouts.

## Project Status

Workstation setup and repository foundation.