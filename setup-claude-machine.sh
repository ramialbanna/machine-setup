#!/bin/bash

echo "====================================="
echo "Claude Machine Setup Starting"
echo "====================================="

echo ""
echo "Installing core packages..."
brew install node git gh

echo ""
echo "Installing Bun..."
if ! command -v bun >/dev/null 2>&1; then
  curl -fsSL https://bun.sh/install | bash
else
  echo "Bun already installed."
fi

echo ""
echo "Creating standard directories..."
mkdir -p ~/Claude/setup
mkdir -p ~/Claude/tools
mkdir -p ~/Projects
mkdir -p -m 700 ~/.secrets

echo ""
echo "Installing gstack..."
cd ~/Claude/tools

if [ ! -d "gstack" ]; then
  git clone https://github.com/garrytan/gstack.git
else
  echo "gstack already exists."
fi

cd gstack

if command -v bun >/dev/null 2>&1; then
  bun install
else
  echo "Bun not available yet. Restart terminal and rerun."
fi

echo ""
echo "====================================="
echo "Setup Complete"
echo "====================================="

echo ""
echo "Next manual steps:"
echo "1. Restart terminal"
echo "2. Run: gh auth login"
echo "3. Run: claude"
echo "4. Verify plugins"
echo ""